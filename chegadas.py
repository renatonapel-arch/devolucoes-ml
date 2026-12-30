# -*- coding: utf-8 -*-
"""
"Chegou, falta registrar": segura na tela toda caixa entregue no endereço da Napel até alguém
registrar, e cobra sozinho (30/12/2026, pedido do Renato).

- Chegou = entrega no NOSSO endereço (perna seller_address "delivered") ou não-entrega com
  date_returned. NÃO usa o status geral da devolução: ele conta o CD do ML (já deu 42 falsas).
  Conferido em 3 meses: 163 chegadas, nenhuma a menos que o e-mail do ML em 25 de 25 dias.
- Só GET no ML. Não mexe na lista "a caminho", nas conferências nem nas entradas.
- Desligado por padrão: DEVOL_CHEGADAS=1 liga a tela; DEVOL_CHEGADAS_AVISO=1 liga o WhatsApp,
  que vai SÓ para o Renato (RENATO_WHATSAPP). A equipe entra depois, com ok dele.
- Leitura que falhou nunca vale como "nenhuma caixa": a tela mostra e o aviso cobra.
"""
import os, json, time, threading
from datetime import datetime, timedelta, timezone
import requests
import ml, canais, voltas

INI = os.environ.get("DEVOL_CHEGADAS_INICIO", "2026-12-01")      # chegada anterior não entra
POLL_SEG = int(os.environ.get("DEVOL_CHEGADAS_POLL_SEG", "900"))
EXPEDIENTE = (((8, 0), (12, 0)), ((13, 30), (18, 0)))
COBRAR_H = 4                 # meio expediente sem registro = cobra (Renato, 30/12/2026)
PARADA_H = 3                 # horas sem leitura completa = leitura parada
VOLTAS_DIAS = 100            # vendas canceladas/não entregues mais novas que isto são vigiadas
TEMPLATE = "#0475"           # nº no catálogo do gateway: dá para desligar o aviso por lá
LINK = "https://conferente.devolucoes.napel.com.br"
NAO_VOLTA = {"", "cancelled", "expired", "failed"}   # sem devolução ou encerrada: só relê se a reclamação mudar
FALHAS_TOLERADAS = 3         # mais itens sem ler que isto = a rodada não vale como leitura boa

with ml._lock:
    ml._db.execute("""CREATE TABLE IF NOT EXISTS chegadas (order_id TEXT, envio TEXT, claim_id TEXT,
        tipo TEXT, chegou_ts REAL, irmaos TEXT, item TEXT, PRIMARY KEY(order_id, envio))""")
    # o que já foi lido no ML, para não reler o que não muda (o ML limita as consultas)
    ml._db.execute("""CREATE TABLE IF NOT EXISTS chegadas_lidas (chave TEXT PRIMARY KEY, order_id TEXT,
        situacao TEXT, atualizado TEXT, final INT, falhou_ts REAL)""")
    ml._db.commit()


def ligado():
    return os.environ.get("DEVOL_CHEGADAS", "0") == "1"


class Falha(Exception):
    pass


# ---------------- leitura do ML ----------------
def _ler(path, obrigatorio=False):
    """Como ml.g, mas erro vira Falha em vez de None: aqui 'não li' não pode parecer 'não tem'."""
    if not ml._tok["access"]:
        ml._load_tokens()
    cod = None
    for t in range(5):
        time.sleep(0.2)
        usado = ml._tok["access"]
        try:
            r = ml._sess.get("https://api.mercadolibre.com" + path,
                             headers={"Authorization": "Bearer " + (usado or "")}, timeout=20)
            cod = r.status_code
        except requests.RequestException as e:
            cod = type(e).__name__
        if cod in (200, 206):
            return r.json()
        if cod == 404 and not obrigatorio:
            return {}
        if cod in (403, 404):
            break                  # insistir não muda a resposta
        if cod == 401:
            with ml._lock:
                if ml._tok["access"] == usado:      # outra thread pode já ter renovado
                    ml._refresh_token()
            continue
        time.sleep((3 if cod == 429 else 1.5) * (t + 1))    # 429 = limite do ML: cede a vez ao resto do app
    raise Falha(f"{cod} {path.split('?')[0]}")


def _q(sql, args=()):
    with ml._lock:
        return ml._db.execute(sql, args).fetchall()


def _x(sql, args=()):
    with ml._lock:
        ml._db.execute(sql, args)
        ml._db.commit()


def _ts(iso):
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()


def _ini_ts():
    return datetime.fromisoformat(INI).replace(tzinfo=ml._BR).timestamp()


def _chegou(oid, envio, claim, tipo, ts):
    if ts >= _ini_ts():
        _x("INSERT OR IGNORE INTO chegadas(order_id,envio,claim_id,tipo,chegou_ts) VALUES(?,?,?,?,?)",
           (str(oid), str(envio), claim, tipo, ts))


def _lida(chave, oid, situacao, atualizado, final):
    _x("INSERT OR REPLACE INTO chegadas_lidas VALUES(?,?,?,?,?,NULL)",
       (chave, str(oid), situacao or "", atualizado, int(final)))


def _nao_lida(chave, oid, erro, falhas):
    """Item que não deu para ler fica marcado e volta em toda rodada até ler."""
    falhas.append(f"{chave} {type(erro).__name__} {erro}")
    _x("INSERT OR IGNORE INTO chegadas_lidas VALUES(?,?,'falhou',NULL,0,NULL)", (chave, str(oid)))
    _x("UPDATE chegadas_lidas SET situacao='falhou', final=0, falhou_ts=COALESCE(falhou_ts,?) WHERE chave=?",
       (time.time(), chave))


def _varrer_devolucoes(desde, falhas):
    lidas = {r["chave"]: r for r in _q("SELECT * FROM chegadas_lidas WHERE chave LIKE 'c:%'")}
    ler = {c[2:]: (r["order_id"], r["atualizado"]) for c, r in lidas.items()
           if not r["final"] and r["situacao"] not in NAO_VOLTA}
    for st in ("opened", "closed"):
        for off in range(0, 3000, 50):
            d = _ler(f"/post-purchase/v1/claims/search?status={st}&limit=50&offset={off}"
                     "&sort=last_updated:desc", True).get("data") or []
            for c in d:
                cid, lu = str(c["id"]), str(c.get("last_updated"))
                if any(p.get("role") == "complainant" and str(p.get("user_id")) == str(ml._tok["seller"])
                       for p in c.get("players") or []):
                    continue        # compra da própria Napel no ML: não é devolução nossa
                r = lidas.get("c:" + cid)
                if r and r["final"]:
                    continue
                if st == "opened" or (lu[:10] >= desde and not (r and r["atualizado"] == lu)):
                    ler[cid] = (str(c["resource_id"]), lu)
            if len(d) < 50 or (st == "closed" and str(d[-1].get("last_updated"))[:10] < desde):
                break
        else:
            raise Falha("reclamações demais para as páginas lidas")
    for cid, (oid, lu) in ler.items():
        try:
            rt, chegou = _ler(f"/post-purchase/v2/claims/{cid}/returns"), None
            for s in rt.get("shipments") or []:
                if s.get("status") == "delivered" and (s.get("destination") or {}).get("name") == "seller_address":
                    chegou = (_ler(f"/shipments/{s['shipment_id']}", True).get("status_history") or {}).get("date_delivered")
                    if not chegou:
                        raise Falha("entrega sem data")
                    _chegou(oid, s["shipment_id"], cid, "devolucao", _ts(chegou))
            _lida("c:" + cid, oid, rt.get("status"), lu, bool(chegou))
        except Exception as e:
            _nao_lida("c:" + cid, oid, e, falhas)


def _varrer_nao_entregues(falhas):
    """Venda que não foi entregue ou que o ML cancelou depois do despacho. As duas buscas juntas
    acharam 25 de 25 casos reais (nov e dez/2026); só a primeira achava 24."""
    if not ml._tok["seller"]:
        ml._load_tokens()
    de = (ml._now() - timedelta(days=VOLTAS_DIAS)).strftime("%Y-%m-%dT00:00:00.000-03:00")
    prontos = {r["chave"] for r in _q("SELECT chave FROM chegadas_lidas WHERE chave LIKE 's:%' AND final=1")}
    ler = {}
    for filtro in ("shipping.status=not_delivered", "order.status=cancelled"):
        for off in range(0, 3000, 50):
            d = _ler(f"/orders/search?seller={ml._tok['seller']}&{filtro}&order.date_created.from={de}"
                     f"&sort=date_desc&limit=50&offset={off}", True).get("results") or []
            for o in d:
                sid = (o.get("shipping") or {}).get("id")
                if sid and f"s:{sid}" not in prontos:
                    ler[str(sid)] = str(o["id"])
            if len(d) < 50:
                break
        else:
            raise Falha("vendas demais para as páginas lidas")
    for sid, oid in ler.items():
        try:
            sh = _ler(f"/shipments/{sid}", True)
            h = sh.get("status_history") or {}
            if h.get("date_returned"):
                _chegou(oid, sid, None, "nao_entrega", _ts(h["date_returned"]))
            # nunca saiu daqui = nunca volta; entregue ao cliente = se voltar, vem por reclamação;
            # saiu e não chegou a ninguém = continua vigiando
            _lida("s:" + sid, oid, sh.get("substatus") or sh.get("status"), None,
                  bool(h.get("date_returned")) or not h.get("date_shipped") or sh.get("status") == "delivered")
        except Exception as e:
            _nao_lida("s:" + sid, oid, e, falhas)


def varrer():
    """Uma rodada. O 'lido em' só anda se as buscas funcionaram e quase tudo foi lido; o que ficou
    sem ler volta na próxima e, passadas PARADA_H horas, aparece na tela e no aviso."""
    falhas, buscas, ate = [], [], ml._kv_get("cheg_ate")
    base = datetime.fromisoformat(ate) - timedelta(days=3) if ate else datetime.fromisoformat(INI) - timedelta(days=30)
    for f in (lambda: _varrer_devolucoes(base.strftime("%Y-%m-%d"), falhas), lambda: _varrer_nao_entregues(falhas)):
        try:
            f()
        except Exception as e:
            buscas.append(f"{type(e).__name__} {e}")
    for nome, f in voltas.fontes().items():      # cada fonte com a sua hora: uma parada não esconde a outra
        try:
            f(_q, _x, _chegou)
            ml._kv_set("cheg_lido_" + nome, str(time.time()))
        except Exception as e:
            ml.dbg(f"CHEGADAS {nome} não lida: {type(e).__name__} {e}")
    _completar()
    if falhas or buscas:
        ml.dbg(f"CHEGADAS não leu {len(buscas)} busca(s) e {len(falhas)} item(ns): {(buscas + falhas)[:3]}")
    if not buscas and len(falhas) <= FALHAS_TOLERADAS:
        ml._kv_set("cheg_ate", ml._now().strftime("%Y-%m-%d"))
        ml._kv_set("cheg_lido_ts", str(time.time()))
    return buscas + falhas


def _completar():
    """Produto, comprador e carrinho das que faltam registrar. Falhou = a caixa aparece mesmo assim."""
    for r in _faltam():
        try:
            if r["order_id"].startswith(("SHP-", "LOJA-", "ME-")):      # Shopee, loja ou etiqueta sem venda
                it = canais.buscar(r["order_id"]) if r["item"] is None else None
                if it and it.get("found"):
                    _x("UPDATE chegadas SET item=? WHERE order_id=?", (json.dumps(it["item"], ensure_ascii=False), r["order_id"]))
                continue
            if r["irmaos"] is None:
                p = _ler(f"/orders/{r['order_id']}", True).get("pack_id")
                ped = _ler(f"/packs/{p}").get("orders") or [] if p else []
                _x("UPDATE chegadas SET irmaos=? WHERE order_id=?",
                   (json.dumps([str(o["id"]) for o in ped] + ([str(p)] if p else [])), r["order_id"]))
            if r["item"] is None:
                it = ml.build_item(r["order_id"])
                if it:
                    _x("UPDATE chegadas SET item=? WHERE order_id=?", (json.dumps(it, ensure_ascii=False), r["order_id"]))
        except Exception as e:
            ml.dbg(f"CHEGADAS completar {r['order_id']}: {e}")


# ---------------- o que falta registrar ----------------
def _registradas():
    """{venda: hora do último registro}. Registro = etapa gravada ou entrada bipada. Só abrir a
    ficha NÃO conta: em 28/12 uma caixa foi aberta, não registrada, e ficou parada."""
    s, agora = {}, ml._now()
    for r in _q("SELECT order_id, MAX(ts) t FROM entradas WHERE order_id IS NOT NULL GROUP BY order_id"):
        s[str(r["order_id"])] = r["t"] or agora.timestamp()
    for oid, reg in ml._all_regs().items():
        for e in (reg.get("etapas") or {}).values():
            if (e or {}).get("feito") or (e or {}).get("em"):
                s[oid] = max(s.get(oid, 0), _hora_etapa((e or {}).get("em"), agora))
    return s


def _hora_etapa(em, agora):
    """'dd/mm HH:MM' (o app grava sem o ano) → instante mais recente que não esteja no futuro."""
    for ano in (agora.year, agora.year - 1):
        try:
            t = datetime.strptime(f"{ano}/{em}", "%Y/%d/%m %H:%M").replace(tzinfo=ml._BR)
        except ValueError:
            continue
        if t <= agora + timedelta(days=1):
            return t.timestamp()
    return agora.timestamp()


def _faltam():
    """Cada caixa (venda + envio) sem registro. Num carrinho os pedidos vêm no MESMO envio: basta
    registrar um. Pedido do carrinho que voltou em outra caixa não esconde esta."""
    reg, caixas = _registradas(), _q("SELECT * FROM chegadas ORDER BY chegou_ts")
    envios, prim = {}, {}
    for r in caixas:
        envios.setdefault(r["order_id"], set()).add(r["envio"])
        if r["tipo"] == "shopee":
            prim.setdefault(r["order_id"], r["envio"])
    def registrada(r):
        irm = [i for i in json.loads(r["irmaos"] or "[]") if i not in envios or r["envio"] in envios[i]]
        if prim.get(r["order_id"]) == r["envio"]:      # 1ª caixa: a Shopee já marcou a chegada 5 dias depois do nosso registro
            return r["order_id"] in reg
        # 1 dia de folga: em 3 meses, nenhum registro foi feito mais de 24 h antes de o ML dar a chegada
        return any(reg.get(i, 0) >= r["chegou_ts"] - 86400 for i in [r["order_id"], *irm])
    return [r for r in caixas if not registrada(r)]


def _feriados():
    hoje = ml._now().strftime("%Y-%m-%d")
    g = json.loads(ml._kv_get("cheg_feriados") or '{"em":"","dias":[]}')
    if g["em"] != hoje:
        try:
            fim = (ml._now() + timedelta(days=15)).strftime("%Y-%m-%d")
            r = requests.get("https://clavis.napel.com.br/api/v1/feriados/public/dias-parados",
                             params={"filial": "MGA", "inicio": INI, "fim": fim}, timeout=10)
            r.raise_for_status()
            g = {"em": hoje, "dias": [d["data"] for d in r.json()]}
            ml._kv_set("cheg_feriados", json.dumps(g))
        except Exception as e:
            ml.dbg(f"CHEGADAS feriados não lidos, uso os últimos: {e}")
    return set(g["dias"])


def _horas_uteis(ts, fer, agora):
    """Horas de expediente (seg a sex, sem feriado) que a caixa já esperou."""
    ini, d, s = datetime.fromtimestamp(ts, ml._BR), datetime.fromtimestamp(ts, ml._BR).date(), 0
    while d <= agora.date():
        if d.weekday() < 5 and str(d) not in fer:
            for (h1, m1), (h2, m2) in EXPEDIENTE:
                dia = lambda h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=ml._BR)
                s += max(0, (min(agora, dia(h2, m2)) - max(ini, dia(h1, m1))).total_seconds())
        d += timedelta(days=1)
    return s / 3600


def _faltou_na_conta(agora):
    """Prova dos nove: dia em que o e-mail do ML contou mais caixas que a nossa lista."""
    de = max(_ini_ts(), (agora - timedelta(days=10)).timestamp())
    dia, em, li = (lambda t: datetime.fromtimestamp(t, ml._BR).date()), {}, {}
    for r in _q("SELECT chegada_ts,total FROM email_lotes WHERE chegada_ts>=?", (de,)):
        em[dia(r["chegada_ts"])] = em.get(dia(r["chegada_ts"]), 0) + (r["total"] or 0)
    for r in _q("SELECT MIN(chegou_ts) chegou_ts FROM chegadas WHERE tipo NOT IN ('frete_nosso','shopee') GROUP BY envio"):      # o e-mail conta pacotes, só do ML
        li[dia(r["chegou_ts"])] = li.get(dia(r["chegou_ts"]), 0) + 1
    # hoje fica de fora: a leitura pode ainda não ter passado depois do e-mail
    return [{"dia": d.strftime("%d/%m/%Y"), "email": n, "lista": li.get(d, 0)}
            for d, n in sorted(em.items()) if d < agora.date() and n > li.get(d, 0)]


def situacao(agora=None):
    agora = agora or ml._now()
    if not ligado():
        return {"ligado": False, "itens": []}
    fer, itens = _feriados(), []
    for r in _faltam():
        it = json.loads(r["item"]) if r["item"] else {
            "order_id": r["order_id"], "claim_id": r["claim_id"], "produto": "Venda " + r["order_id"],
            "valor": 0.0, "comprador": "—", "qtd": "1", "tipo": r["tipo"], "vol_total": 1,
            "fase": "delivered", "destino": "seller_address"}
        h = _horas_uteis(r["chegou_ts"], fer, agora)
        it.update(conf_status="nao_iniciada", horas_uteis=int(h), cobrar=h >= COBRAR_H,
                  chegou_txt=datetime.fromtimestamp(r["chegou_ts"], ml._BR).strftime("%d/%m/%Y %H:%M"))
        itens.append(it)
    lido = float(ml._kv_get("cheg_lido_ts") or 0)
    nao_lidas = [r["order_id"] for r in _q("SELECT DISTINCT order_id FROM chegadas_lidas WHERE falhou_ts<?",
                                           (agora.timestamp() - PARADA_H * 3600,))]
    paradas = [n for n in voltas.fontes()
               if agora.timestamp() - float(ml._kv_get("cheg_lido_" + n) or 0) > PARADA_H * 3600]
    return {"ligado": True, "itens": itens, "fontes_paradas": paradas,
            "caminho": voltas.a_caminho(_q, _registradas(), {i["order_id"] for i in itens}), "conta_nao_bate": _faltou_na_conta(agora) if lido else [],
            "lido_em": datetime.fromtimestamp(lido, ml._BR).strftime("%d/%m/%Y %H:%M") if lido else None,
            "nao_lidas": nao_lidas, "leitura_parada": agora.timestamp() - lido > PARADA_H * 3600}


# ---------------- cobrança (só para o Renato) ----------------
# agora=True: sem isso o gateway guarda para o boletim do dia seguinte, e silencia texto com "devolução".
def textos(s):
    out = {}
    cob = [i for i in s["itens"] if i["cobrar"]]
    if cob:
        n = len(cob)
        lin = [f"{k}. {i['produto'][:60]}\n   {'sem o número da venda, veio de ' + i['comprador'] if i.get('protocolo') else 'venda ' + i['order_id']}, chegou {i['chegou_txt']}, "
               f"{i['horas_uteis']} horas de trabalho parada" for k, i in enumerate(cob, 1)]
        out["caixas"] = (f"📦 {n} caixa{'s chegaram' if n > 1 else ' chegou'} e ninguém registrou. Preciso de você para cobrar.\n\n"
                         + "\n".join(lin) + "\n\n" + LINK)
    if s["conta_nao_bate"]:
        out["conta"] = ("📦 Caixa fora da lista. Preciso de você.\n\n" + "\n".join(
            f"{d['dia']}: o e-mail do Mercado Livre contou {d['email']} e a lista achou {d['lista']}"
            for d in s["conta_nao_bate"]))
    if s["nao_lidas"]:
        out["nao_lidas"] = ("📦 Vendas que não consegui conferir no Mercado Livre. Preciso de você: veja se a caixa chegou.\n\n"
                            + "\n".join("venda " + o for o in s["nao_lidas"][:15]))
    if s["fontes_paradas"] and time.time() - _inicio > PARADA_H * 3600:
        out["fontes"] = (f"📦 A lista de caixas parou de ler: {', '.join(s['fontes_paradas'])}. "
                         "Preciso de você: até voltar, caixa nova daí não aparece.")
    if s["leitura_parada"] and time.time() - _inicio > PARADA_H * 3600:     # folga logo depois de ligar
        out["leitura"] = (f"📦 A lista de caixas parou de ler o Mercado Livre. Última leitura boa: "
                          f"{s['lido_em'] or 'nenhuma'}. Preciso de você: até voltar, caixa nova não aparece.")
    return out


def cobrar(agora=None):
    """Seg a sex das 8h30 às 17h30, fora de feriado. Caixa parada: no máximo 1 aviso de manhã e 1 à
    tarde. Os outros tipos: 1 por dia."""
    agora = agora or ml._now()
    if (not ligado() or os.environ.get("DEVOL_CHEGADAS_AVISO", "0") != "1" or agora.weekday() > 4
            or not (8, 30) <= (agora.hour, agora.minute) <= (17, 30) or str(agora.date()) in _feriados()):
        return []
    foi = []
    for tipo, txt in textos(situacao(agora)).items():
        k, hoje = "cheg_aviso_" + tipo, str(agora.date())
        if tipo == "caixas":
            hoje += " manhã" if agora.hour < 13 else " tarde"
        ult = json.loads(ml._kv_get(k) or '{"dia":"","ok":false,"n":0}')
        if ult["dia"] != hoje:
            ult = {"dia": hoje, "ok": False, "n": 0}
        if ult["ok"] or ult["n"] >= ml.WATCH_WHATSAPP_MAX_TENTATIVAS:
            continue
        ult["n"] += 1
        ult["ok"] = bool(ml._whatsapp(txt, agora=True, template_id=TEMPLATE))
        ml._kv_set(k, json.dumps(ult))
        foi.append((tipo, ult["ok"]))
    return foi


_inicio = time.time()


def _loop():
    while True:
        for f in (varrer, cobrar):       # a cobrança roda mesmo se a leitura quebrar
            try:
                f()
            except Exception as e:
                ml.dbg(f"CHEGADAS {f.__name__} erro: {type(e).__name__} {e}")
        time.sleep(POLL_SEG)


def start():
    if ligado():
        threading.Thread(target=_loop, daemon=True).start()
