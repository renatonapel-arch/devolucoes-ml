# -*- coding: utf-8 -*-
"""python -m unittest discover -s tests   (sem rede: o ML e o WhatsApp são simulados)"""
import os, sys, tempfile, unittest, json, re
from datetime import datetime
from unittest import mock

_d = tempfile.mkdtemp()
os.environ.update(DEVOL_DB_PATH=os.path.join(_d, "t.db"), DEVOL_CACHE_FILE=os.path.join(_d, "c.json"),
                  DEVOL_CHEGADAS="1", DEVOL_CHEGADAS_AVISO="1", DEVOL_CHEGADAS_INICIO="2026-12-01")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ml, chegadas as c
ml._db.execute("PRAGMA synchronous=OFF")      # banco descartável: não espera o disco

T = lambda s: datetime.strptime(s, "%d/%m/%Y %H:%M").replace(tzinfo=ml._BR)
ISO = lambda s: T(s).isoformat()
QUARTA = T("30/12/2026 10:00")


class ML:
    """Mercado Livre de mentira. `quebra` = trechos de caminho que respondem erro."""
    def __init__(s):
        s.claims, s.ret, s.ship, s.vendas, s.packs, s.quebra, s.chamadas = [], {}, {}, [], {}, [], []

    def ler(s, p, obrigatorio=False):
        s.chamadas.append(p)
        if any(q in p for q in s.quebra):
            raise c.Falha("429 " + p)
        if "claims/search" in p:
            return {"data": [x for x in s.claims if x["st"] in p] if "offset=0&" in p else []}
        if "/returns" in p:
            return s.ret.get(p.split("/")[4], {})
        if p.startswith("/shipments/"):
            return s.ship.get(p.split("/")[2], {})
        if "orders/search" in p:
            return {"results": [v for v in s.vendas if v["f"] in p]}
        if p.startswith("/packs/"):
            return {"orders": [{"id": o} for o in s.packs[p.split("/")[2]]]}
        return {"pack_id": next((k for k, v in s.packs.items() if p.split("/")[2] in v), None)}

    def devolucao(s, cid, oid, dest="seller_address", st="delivered", em="28/12/2026 11:15", claim="closed", envio=None):
        envio = envio or "9" + cid
        s.claims.append({"id": cid, "resource_id": oid, "last_updated": "2026-12-28T12:00", "st": claim})
        s.ret[cid] = {"status": st, "shipments": [{"status": st, "shipment_id": envio, "destination": {"name": dest}}]}
        s.ship[envio] = {"status_history": {"date_delivered": ISO(em) if em else None}}


class Chegadas(unittest.TestCase):
    def setUp(self):
        for t in ("chegadas", "chegadas_lidas", "conferencias", "entradas", "email_lotes", "kv"):
            ml._db.execute("DELETE FROM " + t)
        ml._db.commit()
        ml._tok.update(access="x", seller="1")
        ml._kv_set("cheg_feriados", json.dumps({"em": ml._now().strftime("%Y-%m-%d"), "dias": ["2026-12-25", "2027-01-01"]}))
        self.ml, self.zap = ML(), []
        item = lambda oid, o="": {"order_id": oid, "produto": "Mola " + oid, "valor": 10.0, "comprador": "X", "qtd": "1"}
        for p in (mock.patch.object(c, "_ler", self.ml.ler), mock.patch.object(ml, "build_item", item),
                  mock.patch.object(ml, "_whatsapp", lambda m, **k: self.zap.append(m) or True)):
            p.start(); self.addCleanup(p.stop)

    def reg(self, oid, em="28/12 15:00"):
        ml._put_reg(oid, {"order_id": oid, "etapas": {"chegada": {"feito": True, "em": em}}})

    ids = lambda self: [i["order_id"] for i in c.situacao(QUARTA)["itens"]]

    def test_chegou_aqui_aparece_e_cd_do_ml_nao(self):
        self.ml.devolucao("1", "A"); self.ml.devolucao("2", "B", dest="warehouse"); self.ml.devolucao("3", "C", st="shipped")
        self.assertEqual(c.varrer(), []); self.assertEqual(self.ids(), ["A"])

    def test_so_sai_quando_registra(self):
        self.ml.devolucao("1", "A"); c.varrer()
        ml.claim_lock("A", "conferente", "Hudson", {"order_id": "A"})      # só abriu a ficha
        self.assertEqual(self.ids(), ["A"])
        self.reg("A")
        self.assertEqual(self.ids(), [])

    def test_carrinho_basta_um_registrado(self):
        self.ml.devolucao("1", "A"); self.ml.packs["P"] = ["A", "B"]; c.varrer(); self.assertEqual(self.ids(), ["A"])
        self.reg("B"); self.assertEqual(self.ids(), [])

    def test_nao_entregue_e_cancelada(self):
        V = lambda i, f, **h: (self.ml.vendas.append({"id": i, "f": f, "shipping": {"id": "s" + i}}),
                               self.ml.ship.update({"s" + i: {"status_history": h}}))
        V("N", "not_delivered", date_shipped="x", date_returned=ISO("29/12/2026 09:00"))
        V("K", "cancelled", date_shipped="x", date_returned=ISO("29/12/2026 09:30"))
        V("Z", "cancelled")                                              # cancelada sem sair daqui
        V("W", "cancelled", date_shipped="x")                            # saiu, ainda voltando
        c.varrer(); self.assertEqual(self.ids(), ["N", "K"])
        self.ml.ship["sW"]["status_history"]["date_returned"] = ISO("30/12/2026 08:00"); self.ml.chamadas.clear()
        c.varrer(); self.assertEqual(self.ids(), ["N", "K", "W"])
        self.assertEqual([p for p in self.ml.chamadas if p.startswith("/shipments/s")], ["/shipments/sW"])   # não relê o resto

    def test_leitura_que_falhou_nao_vale_como_vazia(self):
        self.ml.devolucao("1", "A"); self.ml.quebra = ["/claims/1/returns"]
        self.assertTrue(c.varrer()); ml._db.execute("UPDATE chegadas_lidas SET falhou_ts=1")
        s = c.situacao(QUARTA); self.assertEqual(s["nao_lidas"], ["A"]); self.assertIn("venda A", c.textos(s)["nao_lidas"])
        self.ml.quebra = []; self.assertEqual(c.varrer(), []); self.assertEqual(self.ids(), ["A"])

    def test_devolucoes_quebradas_nao_impedem_nao_entregues(self):
        self.ml.quebra = ["claims/search"]; self.ml.vendas = [{"id": "N", "f": "not_delivered", "shipping": {"id": "s"}}]
        self.ml.ship["s"] = {"status_history": {"date_returned": ISO("29/12/2026 09:00")}}
        self.assertTrue(c.varrer()); self.assertEqual(self.ids(), ["N"])
        self.assertIsNone(c.situacao(QUARTA)["lido_em"])

    def test_muita_falha_nao_vale_como_leitura_boa(self):
        for i in range(5):
            self.ml.devolucao(str(i), "A%d" % i)
        self.ml.quebra = ["/returns"]; c.varrer(); self.assertIsNone(c.situacao(QUARTA)["lido_em"])

    def test_erro_inesperado_num_item_nao_corta_os_outros(self):
        self.ml.devolucao("1", "A"); self.ml.devolucao("2", "B"); self.ml.ret["1"] = {"shipments": [{"status": "delivered", "destination": {"name": "seller_address"}}]}
        c.varrer(); self.assertEqual(self.ids(), ["B"])

    def test_envio_que_o_ml_nega_nao_some(self):
        self.ml.vendas = [{"id": "N", "f": "cancelled", "shipping": {"id": "s"}}]; self.ml.quebra = ["/shipments/s"]; c.varrer()
        self.ml.quebra = []; self.ml.ship["s"] = {"status_history": {"date_shipped": "x", "date_returned": ISO("29/12/2026 09:00")}}
        c.varrer(); self.assertEqual(self.ids(), ["N"])

    def test_compra_da_napel_fica_de_fora(self):
        self.ml.devolucao("1", "A"); self.ml.claims[0]["players"] = [{"role": "complainant", "user_id": 1}]
        self.assertEqual(c.varrer(), []); self.assertEqual(self.ids(), [])

    def test_carrinho_em_duas_caixas(self):
        self.ml.devolucao("1", "A"); self.ml.devolucao("2", "B"); self.ml.packs["P"] = ["A", "B"]; c.varrer()
        self.reg("A"); self.assertEqual(self.ids(), ["B"])

    def test_carrinho_na_mesma_caixa_registra_uma_vez_e_conta_um_pacote(self):
        self.ml.devolucao("1", "A", envio="E"); self.ml.devolucao("2", "B", envio="E"); self.ml.packs["P"] = ["A", "B"]; c.varrer()
        self.reg("A"); self.assertEqual(self.ids(), [])
        ml._db.execute("INSERT INTO email_lotes(msg_id,chegada_ts,total) VALUES('m',?,2)", (T("28/12/2026 11:30").timestamp(),))
        self.assertEqual(c.situacao(QUARTA)["conta_nao_bate"][0]["lista"], 1)

    def test_segunda_caixa_de_venda_ja_registrada(self):
        self.reg("A", "10/12 09:00"); self.ml.devolucao("1", "A"); c.varrer(); self.assertEqual(self.ids(), ["A"])

    def test_registro_pouco_antes_do_ml_e_virada_do_ano(self):
        self.ml.devolucao("1", "A"); c.varrer(); self.reg("A", "28/12 09:00")
        self.assertEqual(self.ids(), []); self.assertEqual(c._hora_etapa("30/12 10:00", T("05/01/2027 08:00")), QUARTA.timestamp())

    def test_vinda_do_cd_continua_vigiada(self):
        self.ml.devolucao("1", "A", dest="warehouse"); c.varrer(); self.assertEqual(self.ids(), [])
        self.ml.ret["1"]["shipments"].append({"status": "delivered", "shipment_id": "E2", "destination": {"name": "seller_address"}})
        self.ml.ship["E2"] = {"status_history": {"date_delivered": ISO("29/12/2026 09:00")}}
        c.varrer(); self.assertEqual(self.ids(), ["A"])

    def test_entrega_sem_data_e_falha(self):
        self.ml.devolucao("1", "A", em=None); self.assertTrue(c.varrer())

    def test_item_sem_detalhe_aparece_mesmo_assim(self):
        self.ml.devolucao("1", "A")
        with mock.patch.object(ml, "build_item", side_effect=RuntimeError):
            c.varrer()
        self.assertEqual(c.situacao(QUARTA)["itens"][0]["produto"], "Venda A")

    def test_antes_do_inicio_nao_entra(self):
        self.ml.devolucao("1", "A", em="30/11/2026 10:00"); c.varrer(); self.assertEqual(self.ids(), [])

    def test_horas_uteis(self):
        n = lambda a, b: c._horas_uteis(T(a).timestamp(), c._feriados(), T(b))
        self.assertEqual(n("29/12/2026 08:00", "29/12/2026 13:30"), 4)       # almoço não conta
        self.assertEqual(n("29/12/2026 14:00", "30/12/2026 08:00"), 4)       # noite não conta
        self.assertEqual(n("24/12/2026 16:00", "28/12/2026 09:00"), 3)       # pula Natal e fim de semana
        self.assertEqual(n("30/12/2026 10:00", "30/12/2026 09:00"), 0)

    def test_cobra_com_meio_expediente(self):
        self.ml.devolucao("1", "A", em="29/12/2026 08:42"); self.ml.devolucao("2", "B", em="29/12/2026 14:14"); c.varrer()
        self.assertEqual(c.cobrar(T("29/12/2026 11:50")), []); self.assertEqual(c.cobrar(T("29/12/2026 14:05")), [])
        c.cobrar(T("29/12/2026 14:15")); self.assertIn("venda A", self.zap[0]); self.assertNotIn("venda B", self.zap[0])
        self.assertEqual(c.cobrar(T("29/12/2026 17:00")), [])                 # 1 por período
        c.cobrar(T("30/12/2026 08:30")); self.assertIn("venda B", self.zap[1])
        self.assertEqual(c.cobrar(T("30/12/2026 11:00")), [])
        self.assertEqual(c.cobrar(T("30/12/2026 14:00")), [("caixas", True)])

    def test_aviso_so_em_horario(self):
        self.ml.devolucao("1", "A"); c.varrer()
        for q in ("30/12/2026 07:59", "30/12/2026 20:00", "02/01/2027 10:00", "01/01/2027 10:00"):
            self.assertEqual(c.cobrar(T(q)), [])
        with mock.patch.dict(os.environ, DEVOL_CHEGADAS_AVISO="0"):
            self.assertEqual(c.cobrar(QUARTA), [])
        self.assertEqual(self.zap, [])

    def test_envio_que_falha_tenta_3_vezes(self):
        self.ml.devolucao("1", "A"); c.varrer()
        with mock.patch.object(ml, "_whatsapp", lambda m, **k: False):
            self.assertEqual(sum(len(c.cobrar(QUARTA)) for _ in range(6)), 3)

    def test_prova_dos_nove(self):
        self.ml.devolucao("1", "A"); c.varrer()
        ml._db.execute("INSERT INTO email_lotes(msg_id,chegada_ts,total) VALUES('m',?,2)", (T("28/12/2026 11:30").timestamp(),))
        self.assertEqual(c.situacao(QUARTA)["conta_nao_bate"], [{"dia": "28/12/2026", "email": 2, "lista": 1}])
        c.cobrar(QUARTA); self.assertTrue(any("contou 2 e a lista achou 1" in z for z in self.zap))

    def test_leitura_parada_avisa(self):
        c.varrer(); ml._kv_set("cheg_lido_ts", str(T("30/12/2026 05:00").timestamp()))
        with mock.patch.object(c, "_inicio", 0):
            self.assertTrue(c.situacao(QUARTA)["leitura_parada"]); c.cobrar(QUARTA)
        self.assertIn("parou de ler", self.zap[0])

    def test_gateway_nao_silencia_o_texto(self):
        s = {"itens": [{"cobrar": True, "produto": "x", "order_id": "1", "chegou_txt": "28/12/2026 10:00", "horas_uteis": 9}],
             "nao_lidas": ["1"], "conta_nao_bate": [{"dia": "d", "email": 2, "lista": 1}], "leitura_parada": True, "lido_em": None, "fontes_paradas": ["Shopee"]}
        with mock.patch.object(c, "_inicio", 0):
            tx = c.textos(s)
        self.assertEqual(len(tx), 5)
        for t in tx.values():
            self.assertIn("Preciso de você", t); self.assertIsNone(re.search(r"[Dd]evolu[çc][ãa]o", t))

    def test_desligado_nao_faz_nada(self):
        self.ml.devolucao("1", "A"); c.varrer()
        with mock.patch.dict(os.environ, DEVOL_CHEGADAS="0"):
            self.assertEqual(c.situacao(QUARTA), {"ligado": False, "itens": []}); self.assertEqual(c.cobrar(QUARTA), [])


if __name__ == "__main__":
    unittest.main()
