# -*- coding: utf-8 -*-
"""
Volta que não é o Mercado Livre quem traz (30/12/2026): frete nosso (Melhor Envio) e Shopee.
Alimenta a mesma lista de chegadas.py: um lugar só para toda caixa. Só leitura lá fora.

- Frete nosso: etiqueta do Melhor Envio com destino na Napel. Entregou = entra em "chegou, falta
  registrar". A etiqueta não diz de qual venda é: alguém informa uma vez, na tela.
- Shopee: vem do módulo Shopee do Clavis. A Shopee NÃO avisa a chegada, então a caixa fica em
  "a caminho de volta" até alguém registrar.
- Cada fonte liga sozinha: MELHOR_ENVIO_TOKEN e DEVOL_VOLTAS_SHOPEE=1.
"""
import os, json, re, time
from datetime import datetime
import requests
import ml, canais

CEP_NAPEL = "87070000"
FORA = {"pending", "canceled", "cancelled", "expired"}      # etiqueta que não vira caixa
SHOPEE_DIAS = 60             # depois disto sem registro, sai da tela
VENDA = re.compile(r"^(2000\d{10,}|SHP-\d{6}[0-9A-Z]{8}|LOJA-\d{3,7})$")

with ml._lock:
    ml._db.execute("""CREATE TABLE IF NOT EXISTS voltando (chave TEXT PRIMARY KEY, order_id TEXT, canal TEXT,
        produto TEXT, quem TEXT, passo TEXT, desde_ts REAL)""")
    ml._db.execute("CREATE TABLE IF NOT EXISTS voltas_vinculos (protocolo TEXT PRIMARY KEY, order_id TEXT, nome TEXT, em TEXT)")
    ml._db.commit()


class Erro(Exception):
    pass


def fontes():
    """{nome na tela: função que lê}. Só as ligadas."""
    f = {}
    if os.environ.get("MELHOR_ENVIO_TOKEN"):
        f["frete nosso"] = frete_nosso
    if os.environ.get("DEVOL_VOLTAS_SHOPEE") == "1":
        f["Shopee"] = shopee
    return f


def _ts(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=ml._BR)).timestamp()


def _me(pagina):
    r = requests.get("https://melhorenvio.com.br/api/v2/me/orders", params={"per_page": 50, "page": pagina}, timeout=20,
                     headers={"Accept": "application/json", "User-Agent": "devolucoes-ml",
                              "Authorization": "Bearer " + os.environ["MELHOR_ENVIO_TOKEN"]})
    if r.status_code != 200:
        raise Erro(f"Melhor Envio respondeu {r.status_code}")
    return r.json()


def _para_napel(to):
    return (re.sub(r"\D", "", str(to.get("postal_code"))) == CEP_NAPEL
            or ("napel" in str(to.get("name")).lower() and "maring" in str(to.get("city")).lower()))


def frete_nosso(q, x, chegou):
    etiquetas, p = [], 1
    while True:
        d = _me(p)
        etiquetas += d["data"]
        if p >= d["last_page"]:
            break
        p += 1
    vinc = {r["protocolo"]: r["order_id"] for r in q("SELECT * FROM voltas_vinculos")}
    a_caminho = []
    for e in etiquetas:
        de = e.get("from") or {}
        if not _para_napel(e.get("to") or {}) or _para_napel(de) or e["status"] in FORA:
            continue
        prot = e["protocol"]
        oid = vinc.get(prot) or "ME-" + prot
        prod = ", ".join(i.get("name") or "" for i in (e.get("products") or [])[:2]) or "Caixa sem descrição"
        if e.get("delivered_at"):
            chegou(oid, prot, None, "frete_nosso", _ts(e["delivered_at"]))
            if oid.startswith("ME-"):
                x("UPDATE chegadas SET item=?, irmaos='[]' WHERE envio=? AND item IS NULL", (json.dumps(
                    {"order_id": oid, "protocolo": prot, "produto": prod, "comprador": de.get("name") or "—", "valor": 0.0,
                     "qtd": "1", "tipo": "frete_nosso"}, ensure_ascii=False), prot))
            continue
        passo = ("a transportadora não conseguiu entregar" if e["status"] == "undelivered" else
                 "postada em " + datetime.fromtimestamp(_ts(e["posted_at"]), ml._BR).strftime("%d/%m/%Y")
                 if e.get("posted_at") else "ainda sem data de postagem")
        a_caminho.append(("me:" + prot, oid, "frete nosso", prod, de.get("name") or "—", passo,
                          _ts(e.get("posted_at") or e["created_at"])))
    x("DELETE FROM voltando WHERE canal='frete nosso'")
    for l in a_caminho:
        x("INSERT OR REPLACE INTO voltando VALUES(?,?,?,?,?,?,?)", l)


def _pedidos_shopee():
    r = canais.clavis_get("/shopee/pedidos?f=todos")
    if r.status_code != 200:
        raise Erro(f"Clavis respondeu {r.status_code}")
    d = r.json()
    if d.get("f") != "todos":
        raise Erro("Clavis devolveu outro filtro")
    return d["pedidos"]


def shopee(q, x, chegou):
    """Devolução aberta, ou pedido que já tinha sido postado e foi cancelado (o cliente não recebeu)."""
    for p in _pedidos_shopee():
        postado = next((e.get("quando") for e in p["et"] if e["rotulo"].lower().startswith("postad")), None)
        if p["status"] == "TO_RETURN":
            passo = "devolução aberta na Shopee"
        elif p["status"] == "CANCELLED" and postado:
            passo = "o cliente não recebeu, está voltando"
        else:
            continue
        # guarda a 1ª vez que viu: depois de encerrada, a Shopee não diz mais que era devolução
        x("INSERT OR IGNORE INTO voltando VALUES(?,?,?,?,?,?,?)",
          ("shp:" + p["n"], "SHP-" + p["n"], "Shopee", (p["itens"] or [{}])[0].get("nome") or "Pedido " + p["n"],
           p.get("nome") or "—", passo, _ts(p.get("ultimo") or p["criado"])))
        x("UPDATE voltando SET passo=? WHERE chave=?", (passo, "shp:" + p["n"]))


def a_caminho(q, registradas, chegadas):
    """O que está voltando e ninguém registrou. `chegadas` = vendas que já estão na lista de cima."""
    linhas = q("SELECT * FROM voltando ORDER BY desde_ts")
    no_frete = {r["order_id"] for r in linhas if r["canal"] == "frete nosso"} | chegadas
    velho = time.time() - SHOPEE_DIAS * 86400
    return [{**{k: r[k] for k in ("order_id", "canal", "produto", "quem", "passo")},
             "protocolo": r["chave"][3:] if r["canal"] == "frete nosso" else None,
             "desde": datetime.fromtimestamp(r["desde_ts"], ml._BR).strftime("%d/%m/%Y")}
            for r in linhas if registradas.get(r["order_id"], 0) < r["desde_ts"] - 86400
            and (r["canal"] != "Shopee" or (r["order_id"] not in no_frete and r["desde_ts"] > velho))]


def vincular(q, x, protocolo, venda, nome):
    """Diz de qual venda é a etiqueta. Só aceita venda que o app encontra."""
    venda = str(venda or "").strip().upper().replace(" ", "")
    canal, num = canais.detectar(venda)
    if canal:
        venda = canais.CANAIS[canal]["prefixo"] + num
    if not VENDA.match(venda):
        return {"ok": False, "erro": "Número não reconhecido. Digite o número da venda do Mercado Livre, o pedido da Shopee ou LOJA- e o número."}
    achou = ml.buscar(venda, force_ml=True)
    if not achou.get("found"):
        return {"ok": False, "erro": achou.get("hint") or f"Não achei a venda {venda}. Confira o número."}
    if not (q("SELECT 1 FROM voltando WHERE chave=?", ("me:" + str(protocolo),)) or q("SELECT 1 FROM chegadas WHERE envio=?", (str(protocolo),))):
        return {"ok": False, "erro": "Essa etiqueta não está na lista."}
    oid = str(achou["item"]["order_id"])      # número de carrinho vira o da venda
    x("INSERT OR REPLACE INTO voltas_vinculos VALUES(?,?,?,?)", (str(protocolo), oid, nome, ml._now().strftime("%d/%m/%Y %H:%M")))
    x("UPDATE voltando SET order_id=? WHERE chave=?", (oid, "me:" + str(protocolo)))
    x("UPDATE chegadas SET order_id=?, item=?, irmaos=NULL WHERE envio=? AND tipo='frete_nosso'",
      (oid, json.dumps(achou["item"], ensure_ascii=False), str(protocolo)))
    return {"ok": True, "order_id": oid}
