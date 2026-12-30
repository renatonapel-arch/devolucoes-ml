# -*- coding: utf-8 -*-
import sys, os, json, unittest
from datetime import timedelta
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_chegadas import c, ml, T, QUARTA, ML
import voltas as v, canais


def etq(prot, status="posted", entregue=None, para="Napel Nacional", cep="87070-000", de="Jana", cep_de="16000000", postada="2026-12-18 19:56:14"):
    return {"protocol": prot, "status": status, "created_at": "2026-12-16 13:46:38", "posted_at": postada, "delivered_at": entregue,
            "to": {"name": para, "city": "Maringá", "postal_code": cep}, "from": {"name": de, "postal_code": cep_de},
            "products": [{"name": "Kit 12 filamentos"}]}


def shp(n, chegou=None, lida=True, desde="2026-12-18T14:14:25-03:00", id=None):
    return {"id": id or n, "n": n, "chegou": chegou, "lida": lida, "desde": desde, "passo": "Pedido será devolvido ao vendedor", "nome": "Francisco", "produto": "Molas Civic"}


JANA, CIVIC = "SHP-261202RXG1XGAC", "2612187644S04F"


class Voltas(unittest.TestCase):
    def setUp(self):
        for t in ("chegadas", "chegadas_lidas", "conferencias", "entradas", "email_lotes", "kv", "voltando", "voltas_vinculos"):
            ml._db.execute("DELETE FROM " + t)
        ml._db.commit(); ml._tok.update(access="x", seller="1")
        ml._kv_set("cheg_feriados", json.dumps({"em": ml._now().strftime("%Y-%m-%d"), "dias": []}))
        self.me, self.sh, self.ml, self.zap = [], [], ML(), []
        self.lido = ml._now().replace(hour=17).isoformat()      # leitura de hoje, em qualquer hora que o teste rode
        acha = lambda code, **k: {"found": code != "20009999999999999", "item": {"order_id": code, "produto": "Peça " + code, "canal": "shopee",
                                  "comprador": "X", "valor": 1.0, "qtd": "1"}}
        for p in (mock.patch.object(c, "_ler", self.ml.ler), mock.patch.object(v, "_me", lambda p: {"data": self.me, "last_page": 1}),
                  mock.patch.object(v, "_voltas_shopee", lambda: {"lido_em": self.lido, "voltas": self.sh}), mock.patch.object(canais, "buscar", acha),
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

    def test_shopee_do_caminho_ate_registrar(self):
        self.sh = [shp(CIVIC)]; c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([], ["SHP-" + CIVIC]))
        self.assertEqual(self.sit()["caminho"][0]["passo"], "Pedido será devolvido ao vendedor")
        self.sh = [shp(CIVIC, "2026-12-28T14:19:56-03:00")]; c.varrer()
        self.assertEqual((self.cima(), self.vindo()), (["SHP-" + CIVIC], []))
        c.cobrar(QUARTA); self.assertIn("SHP-" + CIVIC, self.zap[0])
        self.reg("SHP-" + CIVIC); c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([], []))

    def test_shopee_marca_a_chegada_dias_depois_do_registro_e_nao_cobra(self):
        self.reg("SHP-" + CIVIC, "23/12 11:05"); self.sh = [shp(CIVIC, "2026-12-28T14:19:56-03:00")]; c.varrer()     # caso real 2612052YA7F57J
        self.assertEqual((self.cima(), self.vindo()), ([], []))

    def test_shopee_que_saiu_da_lista_sai_da_tela_mas_a_que_chegou_fica(self):
        self.sh = [shp(CIVIC, "2026-12-28T14:19:56-03:00"), shp("2612187644S04G")]; c.varrer()
        self.sh = []; c.varrer(); self.assertEqual((self.cima(), self.vindo()), (["SHP-" + CIVIC], []))

    def test_shopee_sem_rastreio_ou_robo_parado_avisa_e_mostra_o_que_leu(self):
        for quebra in ({"lida": False}, {}):
            ml._kv_set("cheg_lido_Shopee", "0")
            self.sh = [shp(CIVIC, "2026-12-28T14:19:56-03:00"), shp("2612187644S04G", **quebra)]
            self.lido = self.lido if quebra else (ml._now() - timedelta(days=2)).isoformat()
            c.varrer(); self.assertEqual((self.cima(), self.vindo()), (["SHP-" + CIVIC], ["SHP-2612187644S04G"]))
            self.assertEqual(ml._kv_get("cheg_lido_Shopee"), "0")

    def test_segunda_devolucao_do_mesmo_pedido_nao_some(self):
        um = shp(CIVIC, "2026-12-22T10:00:00-03:00", id="R1"); self.reg("SHP-" + CIVIC, "22/12 11:00")
        self.sh = [um, shp(CIVIC, id="R2")]; c.varrer(); self.assertEqual((self.cima(), self.vindo()), ([], ["SHP-" + CIVIC]))
        self.sh = [um, shp(CIVIC, "2026-12-29T10:00:00-03:00", id="R2")]; c.varrer(); self.assertEqual((self.cima(), self.vindo()), (["SHP-" + CIVIC], []))
        self.reg("SHP-" + CIVIC, "29/12 15:00"); self.assertEqual(self.cima(), [])

    def test_de_noite_vale_a_ultima_leitura_do_dia(self):
        for agora, lido, vale in (("30/12/2026 08:30", "29/12/2026 17:20", True), ("30/12/2026 08:30", "29/12/2026 12:00", False), ("30/12/2026 23:00", "30/12/2026 17:20", True),
                                  ("30/12/2026 11:00", "30/12/2026 09:30", True), ("30/12/2026 11:00", "30/12/2026 07:10", False)):
            self.assertEqual(T(lido).timestamp() >= v._lido_minimo(T(agora)), vale, (agora, lido))

    def test_shopee_por_frete_nosso_aparece_uma_vez(self):
        self.sh, self.me = [shp(JANA[4:])], [etq("P1")]; c.varrer(); self.lig(JANA)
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
