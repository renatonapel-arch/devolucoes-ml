# -*- coding: utf-8 -*-
import sys, os, json, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_chegadas import c, ml, T, QUARTA, ML
import voltas as v, canais


def etq(prot, status="posted", entregue=None, para="Napel Nacional", cep="87070-000", de="Jana", cep_de="16000000", postada="2026-12-18 19:56:14"):
    return {"protocol": prot, "status": status, "created_at": "2026-12-16 13:46:38", "posted_at": postada, "delivered_at": entregue,
            "to": {"name": para, "city": "Maringá", "postal_code": cep}, "from": {"name": de, "postal_code": cep_de},
            "products": [{"name": "Kit 12 filamentos"}]}


def shp(n, status, postado="2026-12-18T14:14:25-03:00"):
    return {"n": n, "status": status, "criado": "2026-12-17T19:51:40-03:00", "ultimo": "2026-12-28T04:17:59-03:00", "nome": "Francisco",
            "itens": [{"nome": "Molas Civic"}], "et": [{"rotulo": "Etiqueta gerada", "quando": "x"}, {"rotulo": "Postado", "quando": postado}]}


JANA, CIVIC = "SHP-261202RXG1XGAC", "2612187644S04F"


class Voltas(unittest.TestCase):
    def setUp(self):
        for t in ("chegadas", "chegadas_lidas", "conferencias", "entradas", "email_lotes", "kv", "voltando", "voltas_vinculos"):
            ml._db.execute("DELETE FROM " + t)
        ml._db.commit(); ml._tok.update(access="x", seller="1")
        ml._kv_set("cheg_feriados", json.dumps({"em": ml._now().strftime("%Y-%m-%d"), "dias": []}))
        self.me, self.sh, self.ml, self.zap = [], [], ML(), []
        acha = lambda code, **k: {"found": code != "20009999999999999", "item": {"order_id": code, "produto": "Peça " + code, "canal": "shopee",
                                  "comprador": "X", "valor": 1.0, "qtd": "1"}}
        for p in (mock.patch.object(c, "_ler", self.ml.ler), mock.patch.object(v, "_me", lambda p: {"data": self.me, "last_page": 1}),
                  mock.patch.object(v, "_pedidos_shopee", lambda: self.sh), mock.patch.object(canais, "buscar", acha),
                  mock.patch.object(ml, "buscar", acha), mock.patch.object(ml, "build_item", lambda o: acha(o)["item"]),
                  mock.patch.object(ml, "_whatsapp", lambda m, **k: self.zap.append(m) or True),
                  mock.patch.dict(os.environ, MELHOR_ENVIO_TOKEN="t", DEVOL_VOLTAS_SHOPEE="1")):
            p.start(); self.addCleanup(p.stop)

    sit = lambda self: c.situacao(QUARTA)
    cima = lambda self: [i["order_id"] for i in self.sit()["itens"]]
    vindo = lambda self: [i["order_id"] for i in self.sit()["caminho"]]
    lig = lambda self, venda, p="P1": v.vincular(c._q, c._x, p, venda, "Hudson")

    def reg(self, oid, em="30/12 09:00"):
        ml._put_reg(oid, {"order_id": oid, "etapas": {"chegada": {"feito": True, "em": em}}})

    def test_frete_nosso_do_caminho_ate_registrar(self):
        self.me = [etq("P1")]; c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([], ["ME-P1"]))
        self.assertTrue(self.lig("261202rxg1xgac")["ok"]); self.assertEqual(self.vindo(), [JANA])
        self.me = [etq("P1", "delivered", "2026-12-22 15:49:41")]; c.varrer()
        self.assertEqual((self.cima(), self.vindo()), ([JANA], [])); self.assertEqual(self.sit()["itens"][0]["produto"], "Peça " + JANA)
        self.reg(JANA); c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([], []))

    def test_chegou_sem_saber_a_venda_cobra_e_vincula_depois(self):
        self.me = [etq("P1", "delivered", "2026-12-22 15:49:41")]; c.varrer()
        self.assertEqual(self.cima(), ["ME-P1"]); c.cobrar(QUARTA); self.assertIn("veio de Jana", self.zap[0])
        self.assertTrue(self.lig("2000020094064588")["ok"]); self.assertEqual(self.sit()["itens"][0]["produto"], "Peça 2000020094064588"); c.varrer(); self.assertEqual(self.cima(), ["2000020094064588"])
        self.assertTrue(self.lig(JANA)["ok"]); c.varrer(); self.assertEqual(self.cima(), [JANA])       # corrige vínculo errado

    def test_vinculo_ruim_e_recusado(self):
        self.me = [etq("P1")]; c.varrer()
        for ruim in ("", "abc", "20009999999999999"):
            self.assertFalse(self.lig(ruim)["ok"])
        self.assertFalse(self.lig(JANA, "OUTRA")["ok"]); self.assertEqual(self.vindo(), ["ME-P1"])

    def test_so_etiqueta_que_vem_para_a_napel(self):
        self.me = [etq("P1", para="Cliente", cep="01000000"), etq("P2", "canceled"), etq("P3", para="Renato", cep="87070000"),
                   etq("P4", cep_de="87070000"), etq("P5", "delivered", "2026-09-11 15:16:29")]
        c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([], ["ME-P3"]))

    def test_shopee_fica_ate_registrar(self):
        self.sh = [shp(CIVIC, "CANCELLED"), shp("2612187644S04G", "CANCELLED", None), shp("2612187644S04H", "COMPLETED")]
        c.varrer(); self.assertEqual(self.vindo(), ["SHP-" + CIVIC]); self.assertEqual(self.cima(), [])
        self.sh = [shp(CIVIC, "COMPLETED")]; c.varrer(); self.assertEqual(self.vindo(), ["SHP-" + CIVIC])
        self.reg("SHP-" + CIVIC); self.assertEqual(self.vindo(), [])

    def test_shopee_por_frete_nosso_aparece_uma_vez(self):
        self.sh, self.me = [shp(JANA[4:], "TO_RETURN")], [etq("P1")]; c.varrer(); self.lig(JANA)
        self.assertEqual(self.vindo(), [JANA])
        self.me = [etq("P1", "delivered", "2026-12-29 15:49:41")]; c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([JANA], []))

    def test_fonte_quebrada_avisa_e_nao_apaga_nem_para_o_ml(self):
        self.me = [etq("P1")]; c.varrer()
        with mock.patch.object(v, "_me", side_effect=v.Erro("500")):
            self.ml.devolucao("1", "A"); self.assertEqual(c.varrer(), [])
        self.assertEqual((self.cima(), self.vindo()), (["A"], ["ME-P1"]))
        ml._kv_set("cheg_lido_frete nosso", str(QUARTA.timestamp() - 4 * 3600)); ml._kv_set("cheg_lido_Shopee", str(QUARTA.timestamp()))
        self.assertEqual(self.sit()["fontes_paradas"], ["frete nosso"])

    def test_frete_nosso_nao_esconde_falta_do_ml(self):
        self.ml.devolucao("1", "A"); self.me = [etq("P1", "delivered", "2026-12-28 15:49:41")]; c.varrer()
        ml._db.execute("INSERT INTO email_lotes(msg_id,chegada_ts,total) VALUES('m',?,2)", (T("28/12/2026 11:30").timestamp(),))
        self.assertEqual(self.sit()["conta_nao_bate"], [{"dia": "28/12/2026", "email": 2, "lista": 1}])

    def test_sem_ligar_nada_muda(self):
        with mock.patch.dict(os.environ, MELHOR_ENVIO_TOKEN="", DEVOL_VOLTAS_SHOPEE="0"):
            self.me = [etq("P1")]; self.ml.devolucao("1", "A"); c.varrer()
            self.assertEqual((self.cima(), self.vindo(), self.sit()["fontes_paradas"]), (["A"], [], []))


if __name__ == "__main__":
    unittest.main()
