# -*- coding: utf-8 -*-
"""Celeste no MarketZap (25/11/2026): cliente da API, canal, gateway, orquestrador e jobs — tudo com mocks, sem rede."""
import importlib
import json
import sys
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from celeste.comum import config

SETOR_CELESTE, SETOR_PASSAGEM, CANAL = 40523, 38306, 934
NUM_OFICIAL = "658241090708883"


# ----------------------------------------------------------------- dublês
class Resp:
    def __init__(self, status=200, dados=None, headers=None):
        self.status_code, self._d, self.headers = status, dados, headers or {}
        self.content = b"x" if dados is not None else b""

    def json(self):
        return self._d


class HTTP:
    """Sessão falsa: `rotas` = lista de (método, trecho da URL, função(kw) -> Resp | Resp). Guarda as chamadas."""
    def __init__(self, rotas):
        self.rotas, self.chamadas = rotas, []

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def request(self, metodo, url, **kw):
        self.chamadas.append((metodo, url, kw))
        for m, trecho, r in self.rotas:
            if m == metodo and trecho in url:
                return r(kw) if callable(r) else r
        raise AssertionError(f"rota não prevista: {metodo} {url}")


@pytest.fixture(autouse=True)
def credenciais(monkeypatch):
    from celeste.ferramentas import mktzap
    monkeypatch.setenv("MKTZAP_COMPANY_ID", "1")
    monkeypatch.setenv("MKTZAP_CLIENT_KEY", "chave-teste")
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", [])   # sem a trava do teste, salvo nos testes que a exercitam
    config.segredo.cache_clear()
    mktzap._cache_token.update(valor=None, ate=0.0)
    yield
    config.segredo.cache_clear()
    mktzap._cache_token.update(valor=None, ate=0.0)


def _token():
    return ("GET", "/company/1/token", Resp(200, {"accessToken": "tok"}))


def _atendimento(id_=10, setor=SETOR_CELESTE, tel="5511999990000", fechado=False, canal=CANAL, atualizado="2026-11-25T10:00:00.000Z",
                 operador=None):
    return {"id": id_, "operator_assigned_id": operador, "protocol": f"1-{id_}", "contact_id": f"waent_934_{id_}", "sector_id": setor, "channelable_id": canal,
            "closed_at": "2026-11-25T11:00:00.000Z" if fechado else None, "updated_at": atualizado,
            "external_ids": [{"key": "phone", "value": tel}]}


# ----------------------------------------------------------------- cliente
def test_token_em_cache_e_bearer():
    from celeste.ferramentas.mktzap import MktZap
    http = HTTP([_token(), ("GET", "/sector", Resp(200, [{"id": SETOR_CELESTE, "name": "Celeste Maria | IA"}]))])
    mz = MktZap(session=http)
    assert mz.setores()[0]["id"] == SETOR_CELESTE
    mz.setores()
    assert sum(1 for m, u, _ in http.chamadas if "/token" in u) == 1                     # token reaproveitado
    assert http.chamadas[1][2]["headers"]["Authorization"] == "Bearer tok"
    assert http.chamadas[0][2]["params"] == {"clientKey": "chave-teste"}


def test_429_espera_e_tenta_de_novo_mantendo_a_pagina():
    from celeste.ferramentas.mktzap import MktZap
    respostas = iter([Resp(429, {"code": "REQUEST_LIMIT_REACHED"}), Resp(200, [_atendimento()])])
    esperas = []
    http = HTTP([_token(), ("GET", "/historycontact", lambda kw: next(respostas))])
    mz = MktZap(session=http, dormir=esperas.append)
    assert mz.atendimentos(contact_id="waent_934_10")[0]["id"] == 10
    assert esperas == [1.0]
    chamadas = [kw for m, u, kw in http.chamadas if "/historycontact" in u]
    assert len(chamadas) == 2 and all(kw["headers"]["x-page"] == "1" for kw in chamadas)


JANELA_FECHADA = {"success": False, "code": 403,
                  "description": "O envio da mensagem não pode ser realizado devido a finalização da janela de conversa livre da Meta."}


def test_envio_espera_a_janela_abrir_depois_do_clique():
    """11/12/2026 (caso ***3500): o MarketZap recusa por janela fechada nos primeiros segundos depois do clique no botão."""
    from celeste.ferramentas.mktzap import MktZap
    respostas = iter([Resp(403, JANELA_FECHADA), Resp(403, JANELA_FECHADA), Resp(200, {"success": True})])
    esperas = []
    http = HTTP([_token(), ("POST", "/send-message-waent", lambda kw: next(respostas))])
    MktZap(session=http, dormir=esperas.append).enviar_texto(10, "Tudo bem. Solicitação encerrada.")
    assert esperas == [3.0, 5.0]
    assert len([u for m, u, kw in http.chamadas if "/send-message-waent" in u]) == 3


def test_janela_realmente_fechada_desiste_depois_das_esperas():
    from celeste.ferramentas.mktzap import MktZap, MktZapErro, ESPERAS_JANELA_S
    esperas = []
    http = HTTP([_token(), ("POST", "/send-message-waent", lambda kw: Resp(403, JANELA_FECHADA))])
    with pytest.raises(MktZapErro, match="janela"):
        MktZap(session=http, dormir=esperas.append).enviar_texto(10, "oi")
    assert esperas == list(ESPERAS_JANELA_S)


def test_erro_generico_logo_depois_do_clique_tambem_espera():
    """11/12/2026 (caso Edvaldo): o MarketZap devolveu 500 "Ocorreu um erro no envio da mensagem" no mesmo segundo do clique."""
    from celeste.ferramentas.mktzap import MktZap
    erro = {"success": False, "code": 500, "description": "Ocorreu um erro no envio da mensagem.\n  Se o problema persistir, entre em contato com o nosso suporte."}
    respostas = iter([Resp(500, erro), Resp(200, {"success": True})])
    esperas = []
    http = HTTP([_token(), ("POST", "/send-message-waent", lambda kw: next(respostas))])
    MktZap(session=http, dormir=esperas.append).enviar_texto(10, "Tudo bem. Até mais!")
    assert esperas == [3.0]


def test_outro_403_nao_espera():
    from celeste.ferramentas.mktzap import MktZap, MktZapErro
    esperas = []
    http = HTTP([_token(), ("POST", "/send-message-waent", lambda kw: Resp(403, {"description": "sem permissão"}))])
    with pytest.raises(MktZapErro):
        MktZap(session=http, dormir=esperas.append).enviar_texto(10, "oi")
    assert esperas == []


def test_401_renova_o_token_uma_vez():
    from celeste.ferramentas.mktzap import MktZap
    respostas = iter([Resp(401, {}), Resp(200, [])])
    http = HTTP([_token(), ("GET", "/sector", lambda kw: next(respostas))])
    MktZap(session=http).setores()
    assert sum(1 for m, u, _ in http.chamadas if "/token" in u) == 2


def test_send_hsm_no_formato_da_api():
    from celeste.ferramentas.mktzap import MktZap
    http = HTTP([_token(), ("POST", "/history/send-hsm", Resp(201, {"history_id": {"success": True, "contact_id": "waent_934_x"}}))])
    MktZap(session=http).enviar_hsm("5511999990000", 77, ["Ana"], nome="Ana", setor_id=SETOR_CELESTE)
    corpo = http.chamadas[-1][2]["json"]
    assert corpo["type"] == "whatsapp-enterprise" and corpo["broker_phone"] == "5511916069009"
    assert corpo["phone_ddi"] == "55" and corpo["phone_number"] == "11999990000"
    assert corpo["sector_id"] == SETOR_CELESTE and corpo["contact_already_exists"] is True and corpo["is_auto"] is True
    assert corpo["messages"] == {"type": "hsm", "content": {"hsm_id": 77, "params": ["Ana"]}}


def test_atendimento_aberto_filtra_canal_fechado_e_telefone():
    from celeste.ferramentas.mktzap import atendimento_aberto
    lista = [_atendimento(1, fechado=True), _atendimento(2, canal=10681), _atendimento(3, tel="5511888880000"),
             _atendimento(4, atualizado="2026-11-25T09:00:00.000Z"), _atendimento(5, atualizado="2026-11-25T12:00:00.000Z")]
    assert atendimento_aberto(lista, CANAL, {"5511999990000"})["id"] == 5
    assert atendimento_aberto(lista, CANAL, {"5511777770000"}) is None


# ----------------------------------------------------------------- canal
class MZ:
    """MktZap falso para o canal."""
    def __init__(self, atendimentos=None, hsm=None):
        self.lista = list(atendimentos or [])
        self.hsm = hsm if hsm is not None else [{"id": 77, "element_name": "resgate_queda_3cm_v2"}]
        self.chamadas = []

    def atendimentos(self, contact_id=None, atualizados_desde=None, protocolo=None, paginas=5):
        self.chamadas.append(("atendimentos", contact_id))
        return [h for h in self.lista if not contact_id or h["contact_id"] == contact_id]

    def templates_hsm(self):
        return self.hsm

    def enviar_hsm(self, telefone, hsm_id, parametros, nome=None, setor_id=None, automatico=True):
        self.chamadas.append(("hsm", telefone, hsm_id, tuple(parametros), setor_id)); self.nomes_hsm = getattr(self, "nomes_hsm", []) + [nome]
        return {"history_id": {"success": True, "contact_id": "waent_934_10"}}

    def enviar_texto(self, history_id, texto):
        self.chamadas.append(("texto", history_id, texto)); return {"success": True}

    def enviar_midia(self, history_id, tipo, url, legenda="", nome=None):
        self.chamadas.append(("midia", history_id, tipo, url)); return {"success": True}

    def mudar_setor(self, protocolo, setor_id):
        self.chamadas.append(("setor", protocolo, setor_id))
        for h in self.lista:
            if h["protocol"] == protocolo:
                h["sector_id"] = setor_id
        return {"success": True}

    def tirar_do_automatico(self, protocolo):
        self.chamadas.append(("sem_operador", protocolo)); return {"success": True}

    def transferir_operador(self, protocolo, para_usuario, por_usuario):
        self.chamadas.append(("responsavel", protocolo, para_usuario))
        for h in self.lista:
            if h["protocol"] == protocolo:
                h["operator_assigned_id"] = para_usuario
        return {"success": True}

    def finalizar_atendimento(self, protocolo, status_id, usuario_id):
        self.chamadas.append(("finalizar", protocolo, status_id, usuario_id)); return {"success": True}


def _canal(mz, conv=None, leitor=None):
    from celeste.ferramentas.canal import CanalMktZap
    return CanalMktZap(conv if conv is not None else {"contato": "5511999990000"}, mz=mz, leitor_meta=leitor or MagicMock(), dormir=lambda s: None)


def test_template_abre_no_setor_da_celeste_e_grava_o_atendimento():
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE)])
    cz = _canal(mz)
    wid = cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"], imagem_cabecalho="https://x/img.jpg")
    assert wid.startswith("mktzap-")
    assert ("hsm", "5511999990000", 77, ("Ana",), SETOR_CELESTE) in mz.chamadas
    assert not any(c[0] == "setor" for c in mz.chamadas)
    assert cz.campos_conversa() == {"canal": "mktzap", "mktzap_history_id": 10, "mktzap_protocolo": "1-10",
                                    "mktzap_contact_id": "waent_934_10", "mktzap_setor_id": SETOR_CELESTE}


def test_template_que_cai_em_outro_setor_e_movido_para_o_da_celeste():
    mz = MZ([_atendimento(10, setor=32139)])          # lead já tinha atendimento aberto na recepção
    cz = _canal(mz)
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert ("setor", "1-10", SETOR_CELESTE) in mz.chamadas
    assert cz.campos_conversa()["mktzap_setor_id"] == SETOR_CELESTE and cz.campos_conversa()["mktzap_setor_movido_de"] == 32139


def test_template_inexistente_no_mktzap_falha_antes_de_enviar():
    from celeste.ferramentas.mktzap import MktZapErro
    mz = MZ([], hsm=[])
    with pytest.raises(MktZapErro):
        _canal(mz).enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert not any(c[0] == "hsm" for c in mz.chamadas)


def test_mesma_instancia_nao_carrega_atendimento_de_um_lead_para_outro():
    mz = MZ([_atendimento(10, tel="5511999990000"), _atendimento(20, tel="5511888880000")])
    mz.enviar_hsm = lambda telefone, *a, **k: {"history_id": {"success": True, "contact_id": None}}
    cz = _canal(mz, conv={})
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert cz.campos_conversa()["mktzap_history_id"] == 10
    cz.enviar_template("5511888880000", "resgate_queda_3cm_v2", ["Bia"])
    assert cz.campos_conversa()["mktzap_history_id"] == 20


def test_confirmar_atendimento_so_no_setor_da_celeste():
    assert _canal(MZ([_atendimento(10)]), {"contato": "5511999990000", "mktzap_contact_id": "waent_934_10"}).confirmar_atendimento("5511999990000") == (True, "")
    ok, motivo = _canal(MZ([_atendimento(10, setor=SETOR_PASSAGEM)])).confirmar_atendimento("5511999990000")
    assert not ok and "fora do setor" in motivo
    ok, motivo = _canal(MZ([_atendimento(10, fechado=True)])).confirmar_atendimento("5511999990000")
    assert not ok and "sem atendimento" in motivo


def test_texto_e_imagem_vao_para_o_atendimento():
    mz = MZ([_atendimento(10)])
    cz = _canal(mz, {"contato": "5511999990000", "mktzap_history_id": 10})
    assert cz.enviar_texto("5511999990000", "Oi").startswith("mktzap-")
    cz.enviar_imagem_link("5511999990000", "https://x/foto.jpg", "antes e depois")
    assert ("texto", 10, "Oi") in mz.chamadas and ("midia", 10, "image", "https://x/foto.jpg") in mz.chamadas


def test_video_vai_pelo_mktzap_como_link_ou_pela_meta(monkeypatch):
    mz = MZ([_atendimento(10)])
    leitor = MagicMock(); leitor.enviar_video_link.return_value = "wamid.V"
    cz = _canal(mz, {"contato": "5511999990000", "mktzap_history_id": 10}, leitor)
    monkeypatch.setitem(config.parametros()["mktzap"], "video", "mktzap")   # 03/12/2026: vídeo de verdade pelo MarketZap
    assert cz.enviar_video_link("5511999990000", "https://x/v.mp4").startswith("mktzap-")
    assert ("midia", 10, "video", "https://x/v.mp4") in mz.chamadas and not leitor.enviar_video_link.called
    assert not any(c[0] == "texto" for c in mz.chamadas)
    monkeypatch.setitem(config.parametros()["mktzap"], "video", "link")
    cz.enviar_video_link("5511999990000", "https://x/v.mp4")
    assert ("texto", 10, "https://x/v.mp4") in mz.chamadas and not leitor.enviar_video_link.called
    monkeypatch.setitem(config.parametros()["mktzap"], "video", "meta")
    assert cz.enviar_video_link("5511999990000", "https://x/v.mp4") == "wamid.V"


def test_passagem_para_comercial_resgate():
    mz = MZ([_atendimento(10)])
    r = _canal(mz).passar_para_equipe("5511999990000")
    assert r == {"protocolo": "1-10", "setor": SETOR_PASSAGEM, "conferido": True}
    assert [c for c in mz.chamadas if c[0] in ("setor", "sem_operador")] == [("sem_operador", "1-10"), ("setor", "1-10", SETOR_PASSAGEM), ("sem_operador", "1-10")]   # 14/12/2026: tira o responsável antes e depois


def test_passagem_que_nao_fica_no_setor_e_repetida_e_avisada():
    """14/12/2026 (finais 1482, 4941 e 0580): o MarketZap respondia "sucesso" e o atendimento seguia na caixinha da Celeste."""
    from celeste.ferramentas.canal import usuario_celeste
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE, operador=usuario_celeste())])
    vezes = {"n": 0}
    def teimoso(protocolo, setor_id):   # só na 2ª tentativa o setor muda de verdade
        vezes["n"] += 1
        mz.chamadas.append(("setor", protocolo, setor_id))
        if vezes["n"] >= 2:
            mz.lista[0]["sector_id"] = setor_id; mz.lista[0]["operator_assigned_id"] = None
        return {"success": True}
    mz.mudar_setor = teimoso
    r = _canal(mz).passar_para_equipe("5511999990000")
    assert r["conferido"] is True and vezes["n"] == 2
    mz2 = MZ([_atendimento(10, setor=SETOR_CELESTE)])
    mz2.mudar_setor = lambda p, s: {"success": True}   # nunca muda
    mz2.atendimentos = lambda contact_id=None, **k: [_atendimento(10, setor=SETOR_CELESTE)]
    assert _canal(mz2).passar_para_equipe("5511999990000")["conferido"] is False


def test_lida_desligada_e_midia_pela_meta_do_numero_oficial():
    leitor = MagicMock()
    cz = _canal(MZ(), leitor=leitor)
    cz.marcar_lida("mktzap-abc"); cz.marcar_lida("wamid.X"); cz.baixar_midia("m1")
    assert not leitor.marcar_lida.called   # a Meta recusa (code 10) no número oficial
    leitor.baixar_midia.assert_called_once_with("m1")
    from celeste.ferramentas.canal import CanalMktZap
    assert CanalMktZap({}, mz=MZ()).meta().phone_id == NUM_OFICIAL


def test_canal_do_numero_e_escolha_pela_conversa():
    from celeste.ferramentas import canal, meta
    assert canal.canal_do_numero(None) == "meta" and canal.canal_do_numero(meta.PHONE_ID) == "meta"
    assert canal.canal_do_numero(NUM_OFICIAL) == "mktzap" and canal.canal_do_numero("123") is None
    padrao = object()
    assert canal.para_conversa({"canal": "meta"}, padrao) is padrao and canal.para_conversa({}, padrao) is padrao


def test_webhook_traz_o_numero_de_destino():
    from celeste.ferramentas import meta
    payload = {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": NUM_OFICIAL}, "contacts": [{"wa_id": "5511999990000"}],
                                                 "messages": [{"id": "wamid.1", "from": "5511999990000", "timestamp": "1795600000", "type": "text", "text": {"body": "oi"}}],
                                                 "statuses": [{"id": "wamid.2", "status": "read", "timestamp": "1795600000"}]}}]}]}
    evs = meta.normalizar_webhook(payload)
    assert [e["phone_number_id"] for e in evs] == [NUM_OFICIAL, NUM_OFICIAL]


# ----------------------------------------------------------------- Firestore falso
class Doc:
    def __init__(self, store, col, id_): self.s, self.col, self.id = store, col, id_
    def get(self): return self
    @property
    def exists(self): return self.id in self.s.setdefault(self.col, {})
    def to_dict(self): return dict(self.s[self.col].get(self.id) or {}) if self.exists else None
    def set(self, d, merge=False): self.s.setdefault(self.col, {}).setdefault(self.id, {}).update(d)
    def collection(self, nome): return Col(self.s, f"{self.col}/{self.id}/{nome}")
    @property
    def reference(self): return self


class Query:
    def __init__(self, store, col, filtros): self.s, self.col, self.f = store, col, filtros
    def where(self, campo, op, valor): return Query(self.s, self.col, self.f + [(campo, valor)])
    def limit(self, n): return self
    def stream(self):
        for id_, d in list(self.s.setdefault(self.col, {}).items()):
            if all(d.get(c) == v for c, v in self.f):
                yield Doc(self.s, self.col, id_)


class Col(Query):
    def __init__(self, store, col): super().__init__(store, col, [])
    def document(self, id_=None): return Doc(self.s, self.col, id_ or f"novo{len(self.s.setdefault(self.col, {})) + 1}")


class DB:
    def __init__(self): self.store = {}
    def collection(self, nome): return Col(self.store, nome)


@pytest.fixture
def gw(monkeypatch):
    import google.cloud.firestore as fs
    monkeypatch.setattr(fs, "Client", lambda **k: DB())
    sys.modules.pop("celeste.gateway.app", None)
    g = importlib.import_module("celeste.gateway.app")
    monkeypatch.setattr(g, "db", DB())
    agendados = []
    monkeypatch.setattr(g, "_agendar_debounce", lambda cid, tipo: agendados.append(cid))
    g.db.store["config"] = {"atendimento": {"numeros_teste": []}}
    g.agendados = agendados
    from celeste.comum import config
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", ["5511999990000"])   # o número dos testes é o do "teste do MarketZap"
    return g


def _ev(phone_number_id, de="5511999990000", wamid="wamid.1", kind="mensagem"):
    if kind == "status":
        return {"kind": "status", "wamid": wamid, "para": de, "status": "read", "timestamp": 1795600000, "phone_number_id": phone_number_id}
    return {"kind": "mensagem", "wamid": wamid, "de": de, "nome": "Ana", "timestamp": int(datetime.now(timezone.utc).timestamp()),
            "tipo": "text", "texto": "oi", "media_id": None, "mime": None, "botao": None, "contexto": None, "phone_number_id": phone_number_id}


def test_gateway_descarta_mensagem_do_numero_oficial_sem_conversa_da_celeste(gw):
    gw._processar(_ev(NUM_OFICIAL))
    assert not gw.db.store.get("conversas") and gw.agendados == []      # paciente da recepção: nada gravado


def test_gateway_aceita_resposta_de_lead_da_celeste_no_numero_oficial(gw):
    gw.db.store["conversas"] = {"c1": {"contato": "5511999990000", "aberta": True, "canal": "mktzap", "frente": "leads_perdidos"}}
    gw._processar(_ev(NUM_OFICIAL))
    assert gw.agendados == ["c1"] and "wamid.1" in gw.db.store["conversas/c1/mensagens"]


def test_gateway_numero_atual_nao_usa_a_conversa_do_mktzap(gw):
    gw.db.store["conversas"] = {"c1": {"contato": "5511999990000", "aberta": True, "canal": "mktzap", "frente": "leads_perdidos"}}
    gw._processar(_ev(None))                                              # mesmo lead escrevendo ao número atual da Celeste
    assert gw.agendados and gw.agendados[0] != "c1"
    assert "conversas/c1/mensagens" not in gw.db.store


def test_gateway_ignora_status_do_oficial_e_numero_desconhecido(gw):
    gw._processar(_ev(NUM_OFICIAL, kind="status"))
    gw._processar(_ev("999", wamid="wamid.9"))
    assert "status_entrega" not in gw.db.store and not gw.db.store.get("conversas")
    gw._processar(_ev(None, kind="status"))
    assert "wamid.1" in gw.db.store["status_entrega"]


def test_gateway_nao_reabre_conversa_ja_passada_para_a_equipe(gw):
    agora = datetime.now(timezone.utc)
    gw.db.store["conversas"] = {"c1": {"contato": "5511999990000", "aberta": False, "canal": "mktzap", "status": "Encaminhado à recepção",
                                       "ultima_msg_celeste_em": agora}}
    gw._processar(_ev(NUM_OFICIAL))
    assert gw.agendados == [] and gw.db.store["conversas"]["c1"]["aberta"] is False


def test_gateway_reabre_a_conversa_do_lead_que_continua_na_base_da_celeste(gw):
    """07/12/2026 (clínica): lead da Celeste fica com a Celeste. Conversa dela fechada há dias + lead ainda na base = reabre a mesma."""
    from datetime import timedelta
    velha = datetime.now(timezone.utc) - timedelta(days=9)
    gw.db.store["conversas"] = {"c1": {"contato": "5511999990000", "aberta": False, "canal": "mktzap", "status": "Sem resposta (conversa)",
                                       "ultima_msg_celeste_em": velha}}
    gw._processar(_ev(NUM_OFICIAL))
    assert gw.agendados == []                                             # sem lead na base da Celeste: o MarketZap cuida
    gw.db.store["leads"] = {"5511999990000": {"elegivel": True, "opt_out": False, "passo": 2, "canal_esteira": "mktzap"}}
    gw._processar(_ev(NUM_OFICIAL))
    assert gw.agendados == ["c1"] and gw.db.store["conversas"]["c1"]["aberta"] is True
    # saiu da base (agendou, opt-out) ou foi passado à equipe: não reabre
    for lead, status in (({"elegivel": False, "passo": 2, "canal_esteira": "mktzap"}, "Sem resposta (conversa)"),
                         ({"elegivel": True, "opt_out": True, "passo": 2, "canal_esteira": "mktzap"}, "Sem resposta (conversa)"),
                         ({"elegivel": True, "passo": 2, "canal_esteira": "meta"}, "Sem resposta (conversa)"),
                         ({"elegivel": True, "passo": 2, "canal_esteira": "mktzap"}, "Encaminhado à recepção")):
        gw.agendados.clear()
        gw.db.store["leads"] = {"5511999990000": lead}
        gw.db.store["conversas"] = {"c1": {"contato": "5511999990000", "aberta": False, "canal": "mktzap", "status": status, "ultima_msg_celeste_em": velha}}
        gw._processar(_ev(NUM_OFICIAL, wamid=f"wamid.{status}.{len(lead)}.{lead.get('canal_esteira')}"))
        assert gw.agendados == [] and gw.db.store["conversas"]["c1"]["aberta"] is False


def test_gateway_numero_de_teste_escrevendo_do_nada_abre_conversa_de_teste_no_oficial(gw, monkeypatch):
    """03/12/2026: número de teste não precisa de template para a Celeste responder no número oficial.
    09/12/2026 (incidente Tati): só os de mktzap.teste_espontaneo; o resto de numeros_teste (equipe) fica com o MarketZap."""
    from celeste.comum import config
    gw.db.store["config"] = {"atendimento": {"numeros_teste": ["5511999990000", "5511977776666"]}}
    gw._processar(_ev(NUM_OFICIAL, de="5511977776666", wamid="wamid.equipe"))   # teste da equipe, fora de teste_espontaneo: nada
    assert gw.db.store.get("conversas", {}) == {} and gw.agendados == []
    monkeypatch.setitem(config.parametros()["mktzap"], "teste_espontaneo", ["5511999990000"])
    gw._processar(_ev(NUM_OFICIAL))
    (cid, conv), = gw.db.store["conversas"].items()
    assert gw.agendados == [cid] and conv["canal"] == "mktzap" and conv["teste"] is True and conv["frente"] == "leads_perdidos"
    gw._processar(_ev(NUM_OFICIAL, de="5511988887777", wamid="wamid.2"))       # quem não é teste continua descartado
    assert len(gw.db.store["conversas"]) == 1


def test_gateway_no_oficial_so_atende_os_numeros_do_teste_do_mktzap(gw):
    """04/12/2026: número de teste da equipe (em numeros_teste) que não está em mktzap.somente_numeros fica com a equipe,
    escrevendo do nada ou com conversa da Celeste aberta."""
    gw.db.store["config"] = {"atendimento": {"numeros_teste": ["5511999990000", "5511977776666"]}}
    gw._processar(_ev(NUM_OFICIAL, de="5511977776666"))                        # do nada: não abre conversa
    assert not gw.db.store.get("conversas") and gw.agendados == []
    gw.db.store["conversas"] = {"c9": {"contato": "5511977776666", "aberta": True, "canal": "mktzap", "frente": "leads_perdidos", "teste": True}}
    gw._processar(_ev(NUM_OFICIAL, de="5511977776666", wamid="wamid.9"))       # com conversa aberta: também não
    assert gw.agendados == [] and "conversas/c9/mensagens" not in gw.db.store


def test_orquestrador_nao_fala_nem_move_atendimento_fora_do_teste_do_mktzap(orq, monkeypatch):
    from celeste.comum import config
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", ["5511999990000"])
    canal = MagicMock(); canal.nome = "mktzap"
    ref = MagicMock()
    r = orq._bloqueio_mktzap(ref, {"id": "c9", "contato": "5511977776666", "teste": True}, canal)
    assert r and "fora do teste" in r["ignorado"]
    canal.confirmar_atendimento.assert_not_called(); canal.trazer_para_celeste.assert_not_called()


def test_gateway_numero_de_teste_ja_passado_para_a_equipe_continua_com_as_pessoas(gw):
    agora = datetime.now(timezone.utc)
    gw.db.store["config"] = {"atendimento": {"numeros_teste": ["5511999990000"]}}
    gw.db.store["conversas"] = {"c1": {"contato": "5511999990000", "aberta": False, "canal": "mktzap", "status": "Encaminhado à recepção",
                                       "ultima_msg_celeste_em": agora}}
    gw._processar(_ev(NUM_OFICIAL))
    assert gw.agendados == [] and len(gw.db.store["conversas"]) == 1


# ----------------------------------------------------------------- orquestrador
@pytest.fixture
def orq(monkeypatch):
    import google.cloud.firestore as fs
    monkeypatch.setattr(fs, "Client", lambda **k: MagicMock())
    from celeste.orquestrador import app as o
    monkeypatch.setattr(o, "db", MagicMock())
    from celeste.comum import config
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", [])   # sem a trava do teste, salvo no teste que a exercita
    return o


class CanalFalso:
    nome = "mktzap"

    def __init__(self, ok=True, motivo=""):
        self.ok, self.motivo, self.enviados, self.passou = ok, motivo, [], False

    def confirmar_atendimento(self, tel): return self.ok, self.motivo
    def campos_conversa(self): return {"canal": "mktzap", "mktzap_history_id": 10, "mktzap_setor_id": SETOR_CELESTE}
    def passar_para_equipe(self, tel, motivo=None): self.passou = True; return {"protocolo": "1-10", "setor": SETOR_PASSAGEM}
    def enviar_template(self, *a, **k): self.enviados.append(("template", a)); return "mktzap-t"
    def enviar_texto(self, *a): self.enviados.append(("texto", a)); return "mktzap-x"


def test_orquestrador_nao_responde_fora_do_setor(orq):
    ref, conv = MagicMock(), {"contato": "5511999990000", "canal": "mktzap", "id": "c1"}
    r = orq._bloqueio_mktzap(ref, conv, CanalFalso(False, "atendimento no setor 38306, fora do setor da Celeste"))
    assert "fora do setor" in r["ignorado"]
    assert ref.set.call_args[0][0]["pendente_resposta"] is False


def test_orquestrador_responde_no_setor_e_grava_o_atendimento(orq):
    ref, conv = MagicMock(), {"contato": "5511999990000", "canal": "mktzap", "id": "c1"}
    assert orq._bloqueio_mktzap(ref, conv, CanalFalso()) is None
    assert conv["mktzap_history_id"] == 10
    assert orq._bloqueio_mktzap(ref, {"contato": "x"}, orq.meta.Meta.__new__(orq.meta.Meta)) is None   # número atual: sem checagem


def test_orquestrador_traz_atendimento_de_teste_para_o_setor_da_celeste(orq, monkeypatch):
    """03/12/2026: conversa de TESTE fora do setor é movida. 07/12/2026 (clínica): lead da Celeste fica com a Celeste, então a
    conversa de lead real também é trazida de volta (mktzap.trazer_de_volta); com a chave desligada, fica sem resposta."""
    class CanalQueMove(CanalFalso):
        def __init__(self): super().__init__(False, "atendimento no setor 38306, fora do setor da Celeste"); self.moveu = 0
        def trazer_para_celeste(self): self.moveu += 1; return True
    ref, mt = MagicMock(), CanalQueMove()
    assert orq._bloqueio_mktzap(ref, {"contato": "5511999990000", "canal": "mktzap", "id": "c1", "teste": True}, mt) is None and mt.moveu == 1
    mt2 = CanalQueMove()
    assert orq._bloqueio_mktzap(MagicMock(), {"contato": "5511999990000", "canal": "mktzap", "id": "c2"}, mt2) is None and mt2.moveu == 1
    monkeypatch.setitem(config.parametros()["mktzap"], "trazer_de_volta", False)
    mt3 = CanalQueMove()
    r = orq._bloqueio_mktzap(MagicMock(), {"contato": "5511999990000", "canal": "mktzap", "id": "c3"}, mt3)
    assert "fora do setor" in r["ignorado"] and mt3.moveu == 0


def test_erro_do_mktzap_ao_trazer_o_atendimento_tenta_de_novo_e_marca_para_a_rotina(orq, monkeypatch):
    """16/12/2026 (caso final 1910): HTTP 500 na troca de setor. Tenta 3 vezes na hora; se passar, responde; se não, fica marcada
    para a rotina de jobs tentar de novo. Setor protegido é regra: não marca."""
    monkeypatch.setattr(orq.time, "sleep", lambda s: None)

    class CanalInstavel(CanalFalso):
        def __init__(self, falhas, erro="PUT /history/sector-change: HTTP 500"):
            super().__init__(False, "atendimento no setor 32139, fora do setor da Celeste"); self.falhas, self.erro, self.vezes = falhas, erro, 0
        def trazer_para_celeste(self):
            self.vezes += 1
            if self.vezes <= self.falhas:
                raise RuntimeError(self.erro)
            return True
    conv = {"contato": "5511999990000", "canal": "mktzap", "id": "c1"}
    mt = CanalInstavel(2)
    assert orq._bloqueio_mktzap(MagicMock(), dict(conv), mt) is None and mt.vezes == 3
    ref, mt = MagicMock(), CanalInstavel(9)
    r = orq._bloqueio_mktzap(ref, dict(conv), mt)
    gravado = ref.set.call_args[0][0]
    assert "HTTP 500" in r["ignorado"] and mt.vezes == 3 and gravado["mktzap_retentar"] is True and "mktzap_retentativas" in gravado
    ref, mt = MagicMock(), CanalInstavel(9, "atendimento 1-10 está no setor 34184 (protegido): não movido para a Celeste")
    orq._bloqueio_mktzap(ref, dict(conv), mt)
    assert mt.vezes == 1 and ref.set.call_args[0][0]["mktzap_retentar"] is False
    ref = MagicMock()   # deu certo numa tentativa posterior: a marca sai
    assert orq._bloqueio_mktzap(ref, dict(conv, mktzap_retentar=True), CanalFalso()) is None
    assert {"mktzap_retentar": False} in [c[0][0] for c in ref.set.call_args_list]


def test_rotina_tenta_de_novo_so_quem_continua_esperando(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from celeste.jobs import passagens
    agora = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    base = {"aberta": True, "modo": "ia", "ultima": {"direcao": "lead"}, "mktzap_contact_id": "w1", "mktzap_bloqueio_em": agora - timedelta(minutes=10)}
    convs = {"espera": dict(base), "recente": dict(base, mktzap_bloqueio_em=agora - timedelta(minutes=1)),
             "equipe": dict(base, mktzap_contact_id="w2"), "velha": dict(base, mktzap_bloqueio_em=agora - timedelta(hours=20)),
             "respondida": dict(base, ultima={"direcao": "celeste"})}
    docs = []
    for k, v in convs.items():
        d = MagicMock(); d.id = k; d.to_dict.return_value = v; docs.append(d)
    db = MagicMock(); db.collection.return_value.where.return_value.stream.return_value = docs
    mz = MagicMock()
    mz.atendimentos.side_effect = lambda contact_id=None, **k: [{"id": 1, "closed_at": None, "channel_id": passagens.canal.cfg()["canal_id"],
                                                                 "first_operator_answer_at": "2026-12-16T11:00:00Z" if contact_id == "w2" else None}]
    monkeypatch.setattr(passagens.canal, "atendimento_aberto", lambda lista, canal_id, *a: lista[0])
    r = passagens.retentar_bloqueios("http://orq", db=db, mz=mz, agora=agora, dry_run=True)
    assert r == {"pendentes": 5, "chamados": 1, "desistiu": 3, "erros": 0}


def test_trazer_para_celeste_move_o_setor_e_tira_a_atendente():
    mz = MZ([_atendimento(10, setor=SETOR_PASSAGEM)])
    cz = _canal(mz, {"contato": "5511999990000"})
    assert cz.trazer_para_celeste() is False                      # sem atendimento localizado, não mexe em nada
    ok, _ = cz.confirmar_atendimento("5511999990000")
    assert ok is False and cz.trazer_para_celeste() is True
    assert any(c[0] == "setor" and c[2] == SETOR_CELESTE for c in mz.chamadas)


def test_passagem_no_fim_da_resposta_vira_modo_humano(orq):
    ref, cz = MagicMock(), CanalFalso()
    orq._passar_para_equipe_mktzap(ref, {"contato": "5511999990000", "id": "c1"}, cz)
    assert cz.passou
    campos = ref.set.call_args_list[0][0][0]
    assert campos["modo"] == "humano" and campos["mktzap_setor_id"] == SETOR_PASSAGEM


def test_aviso_a_recepcao_no_mktzap_nao_manda_template(orq):
    cz = CanalFalso()
    orq._avisar_recepcao(cz, {"id": "c1", "contato": "5511999990000", "nome": "Ana"}, "quer_humano", "pediu atendente")
    assert cz.enviados == []
    assert orq.db.collection.return_value.document.return_value.set.call_args[0][0]["canal"] == "mktzap"


def test_sem_orientacao_a_recepcao_em_conversa_do_mktzap(orq):
    ref = MagicMock()
    r = orq._orientar_recepcao(ref, {"id": "c1", "contato": "5511999990000", "canal": "mktzap"}, forcar=True)
    assert "MarketZap" in r["ignorado"]


# ----------------------------------------------------------------- jobs
def test_registrar_envio_mktzap_abre_conversa_nova_se_a_aberta_e_do_numero_atual(monkeypatch):
    from celeste.jobs import disparos
    db = DB()
    db.store["conversas"] = {"antiga": {"contato": "5511999990000", "aberta": True, "frente": "leads_perdidos"}}
    lead = {"celular": "5511999990000", "nome": "Ana", "conversa_id": "antiga"}
    dec = disparos.Decisao("T1", "teste", 1, 1)
    campos = {"canal": "mktzap", "mktzap_history_id": 10, "mktzap_setor_id": SETOR_CELESTE}
    disparos._registrar_envio(db, "5511999990000", lead, dec, "resgate_queda_3cm_v2", "mktzap-1", datetime.now(timezone.utc), {}, campos)
    nova_id = db.store["leads"]["5511999990000"]["conversa_id"]
    assert nova_id != "antiga" and db.store["conversas"][nova_id]["canal"] == "mktzap"
    assert db.store["conversas"][nova_id]["mktzap_setor_id"] == SETOR_CELESTE
    assert "canal" not in db.store["conversas"]["antiga"]
    assert disparos.campos_canal(object()) == {} and disparos.campos_canal(CanalFalso())["canal"] == "mktzap"


def test_envio_de_teste_so_para_numero_de_teste():
    from celeste.jobs import mktzap_teste
    db = DB()
    db.store["config"] = {"atendimento": {"numeros_teste": ["5511999990000"]}}
    with pytest.raises(ValueError):
        mktzap_teste.enviar("5511888880000", "T1", "Ana", dry_run=True, db=db)
    plano = mktzap_teste.enviar("5511999990000", "T1", "Ana", dry_run=True, db=db)
    assert plano["dry_run"] and plano["setor"] == SETOR_CELESTE and not db.store.get("conversas")
    cz = CanalFalso()
    r = mktzap_teste.enviar("5511999990000", "T1", "Ana", dry_run=False, db=db, canal_mz=cz)
    conv = db.store["conversas"][r["conversa_id"]]
    assert conv["teste"] is True and conv["canal"] == "mktzap" and conv["frente"] == "leads_perdidos" and cz.enviados


def test_envio_de_teste_nao_move_setor_sem_aviso_e_le_o_texto_do_template():
    mz = MZ([_atendimento(10, setor=32139)], hsm=[{"id": 5, "element_name": "resgate_lead_perdido", "template": json.dumps("Oi {{1}} 🗓️"),
                                                  "header_type": "image"}])
    cz = _canal(mz)
    cz.mover_setor = False
    assert cz.texto_do_template("resgate_lead_perdido", ["Ana"]) == "[imagem do template resgate_lead_perdido]\nOi Ana 🗓️"
    cz.enviar_template("5511999990000", "resgate_lead_perdido", ["Ana"])
    assert not any(c[0] == "setor" for c in mz.chamadas) and cz.campos_conversa()["mktzap_setor_id"] == 32139


@pytest.fixture
def sem_responsavel(monkeypatch):
    monkeypatch.setitem(config.parametros()["mktzap"], "celeste_responsavel", False)


def test_template_em_atendimento_de_atendente_vai_para_a_celeste_sem_operador(sem_responsavel):
    """Teste real de 25/11/2026: atendimento aberto desde 06/11 com atendente da recepção voltou ao setor dela quando o lead respondeu."""
    mz = MZ([_atendimento(10, setor=32139, operador=555)])
    cz = _canal(mz)
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    acoes = [c for c in mz.chamadas if c[0] in ("setor", "sem_operador")]
    assert acoes == [("setor", "1-10", SETOR_CELESTE), ("sem_operador", "1-10")]     # primeiro o setor, depois tira a atendente
    campos = cz.campos_conversa()
    assert campos["mktzap_operador_removido"] == 555 and campos["mktzap_setor_movido_de"] == 32139


def test_template_que_o_mktzap_ja_moveu_mas_com_atendente_tira_a_atendente(sem_responsavel):
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE, operador=555)])   # o sector_id do send-hsm já moveu; a atendente ficou
    _canal(mz).enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert [c for c in mz.chamadas if c[0] in ("setor", "sem_operador")] == [("sem_operador", "1-10")]


def test_template_sem_atendente_nao_mexe_no_operador(sem_responsavel):
    mz = MZ([_atendimento(10)])
    _canal(mz).enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert not any(c[0] == "sem_operador" for c in mz.chamadas)


def test_template_poe_a_celeste_como_responsavel():
    """09/12/2026 (clínica): a Celeste aparece como Responsável nos atendimentos dela."""
    from celeste.ferramentas.canal import usuario_celeste
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE)])
    _canal(mz).enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert [c for c in mz.chamadas if c[0] in ("sem_operador", "responsavel")] == [("responsavel", "1-10", usuario_celeste())]


def test_template_com_atendente_passa_para_a_celeste_e_anota_quem_saiu():
    from celeste.ferramentas.canal import usuario_celeste
    mz = MZ([_atendimento(10, setor=32139, operador=555)])
    cz = _canal(mz)
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    acoes = [c for c in mz.chamadas if c[0] in ("setor", "sem_operador", "responsavel")]
    assert acoes == [("setor", "1-10", SETOR_CELESTE), ("responsavel", "1-10", usuario_celeste())]
    assert cz.campos_conversa()["mktzap_operador_removido"] == 555


def test_atendimento_que_ja_e_da_celeste_nao_e_transferido_de_novo():
    from celeste.ferramentas.canal import usuario_celeste
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE, operador=usuario_celeste())])
    cz = _canal(mz)
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    assert not any(c[0] in ("sem_operador", "responsavel") for c in mz.chamadas)


def test_assumir_responsavel_nunca_tira_uma_pessoa_nem_mexe_fora_do_setor():
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE, operador=555), _atendimento(11, setor=32139)])
    for h in mz.lista:
        cz = _canal(mz)
        cz.atendimento = h
        cz.assumir_responsavel()
    assert not any(c[0] == "responsavel" for c in mz.chamadas)


def test_finalizar_aceita_atendimento_com_a_celeste_de_responsavel():
    from celeste.ferramentas.canal import usuario_celeste
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE, operador=usuario_celeste())])
    cz = _canal(mz)
    cz.atendimento = mz.lista[0]
    cz.finalizar("5511999990000", 61827, usuario_celeste())
    assert ("finalizar", "1-10", 61827, usuario_celeste()) in mz.chamadas


def test_encaminhamento_vai_para_o_setor_do_motivo():
    """09/12/2026 (clínica): comercial → Comercial - Closer; receita → Receitas médicas; o resto → Comercial - resgate."""
    for motivo, setor in (("pediu_comercial", 39396), ("receitas_medicas", 34857), ("compra_produtos", 32139), ("reclamacao_reembolso", 32139), ("paciente_em_tratamento", SETOR_PASSAGEM), (None, SETOR_PASSAGEM)):
        mz = MZ([_atendimento(10, setor=SETOR_CELESTE)])
        r = _canal(mz).passar_para_equipe("5511999990000", motivo)
        assert r["setor"] == setor and ("setor", "1-10", setor) in mz.chamadas


def test_texto_curto_sai_inteiro():
    from celeste.ferramentas.canal import dividir_texto
    assert dividir_texto("Oi, tudo bem?") == ["Oi, tudo bem?"]
    assert dividir_texto("   ") == []


def test_texto_longo_quebra_por_paragrafo_e_frase_sem_passar_do_limite():
    from celeste.ferramentas.canal import _tamanho, dividir_texto
    p1 = "Tadeu, nossas consultas vão até as 17h, então depois das 19h não conseguimos. " * 2
    p2 = "Na terça, 01/12, a Dra. Luciana tem às 15h ou às 16h. A agenda dela costuma lotar rápido, quer que eu reserve um desses? 💛"
    texto = p1.strip() + "\n\n" + p2
    pedacos = dividir_texto(texto, 120)
    assert all(_tamanho(x) <= 120 for x in pedacos)
    assert " ".join(" ".join(pedacos).split()) == " ".join(texto.split())   # nada se perde nem muda de ordem
    assert all(x.endswith((".", "?", "💛")) for x in pedacos)                  # quebra no fim de frase


def test_emoji_conta_como_dois_e_palavra_gigante_e_cortada():
    from celeste.ferramentas.canal import _tamanho, dividir_texto
    assert _tamanho("💛") == 2
    assert all(_tamanho(x) <= 10 for x in dividir_texto("💛" * 8, 10))
    assert "".join(dividir_texto("x" * 25, 10)) == "x" * 25


def test_enviar_texto_longo_vira_varias_mensagens_no_mesmo_atendimento(monkeypatch):
    mz = MZ([_atendimento(10)])
    cz = _canal(mz, {"contato": "5511999990000", "mktzap_history_id": 10})
    monkeypatch.setitem(config.parametros()["mktzap"], "limite_texto", 250)
    texto = ("Frase de teste com algum tamanho razoável. " * 12).strip()
    cz.enviar_texto("5511999990000", texto)
    textos = [c[2] for c in mz.chamadas if c[0] == "texto"]
    assert len(textos) >= 2 and all(len(t) <= 250 for t in textos) and " ".join(textos) == texto


def test_texto_ate_o_limite_novo_sai_em_uma_mensagem_so():
    """03/12/2026: o MarketZap subiu o limite para 4000; a Celeste só divide acima de mktzap.limite_texto (3900)."""
    mz = MZ([_atendimento(10)])
    cz = _canal(mz, {"contato": "5511999990000", "mktzap_history_id": 10})
    texto = ("Frase de teste com algum tamanho razoável. " * 40).strip()   # ~1.700 caracteres
    cz.enviar_texto("5511999990000", texto)
    assert [c[2] for c in mz.chamadas if c[0] == "texto"] == [texto]


def test_emoji_do_fim_nao_vira_mensagem_sozinha():
    from celeste.ferramentas.canal import dividir_texto
    frase = "Se preferir outro dia da semana, me fala que eu vejo as opções."
    pedacos = dividir_texto(("Uma frase qualquer de enchimento aqui. " * 5).strip() + " " + frase + " 💛", 200)
    assert pedacos[-1].endswith(frase + " 💛") and all(len(p) > 5 for p in pedacos)


def test_template_sempre_vai_com_o_nome_do_contato(monkeypatch):
    """08/12/2026: o send-hsm sem `name` volta HTTP 400 "Payload inválido" (rodada das 11h20). Ordem: nome da conversa, nome do lead
    que o job informou, e por último o próprio número."""
    mz = MZ([_atendimento(10, setor=SETOR_CELESTE)])
    cz = _canal(mz)
    cz.conv = {}
    cz.nome_contato = "Ana Souza"
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    cz.nome_contato = None
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Ana"])
    cz.conv = {"nome": "Bia Lima"}
    cz.enviar_template("5511999990000", "resgate_queda_3cm_v2", ["Bia"])
    assert mz.nomes_hsm == ["Ana Souza", "5511999990000", "Bia Lima"]


# ----------------------------------------------------------------- 08/12/2026: lead disse que não quer → fecha o atendimento
def test_finish_attendance_no_formato_da_api():
    from celeste.ferramentas.mktzap import MktZap
    http = HTTP([_token(), ("PUT", "/history/finish-attendance", Resp(200, {"success": True}))])
    MktZap(session=http).finalizar_atendimento("1-10", 61827, 555)
    assert http.chamadas[-1][2]["json"] == {"protocol": "1-10", "finish_status": 61827, "closed_by_user": 555}


def test_canal_so_finaliza_atendimento_aberto_no_setor_da_celeste_e_sem_atendente():
    from celeste.ferramentas.mktzap import MktZapErro
    mz = MZ([_atendimento(10)])
    assert _canal(mz).finalizar("5511999990000", 61827, 555) == {"protocolo": "1-10", "status_id": 61827}
    assert mz.chamadas[-1] == ("finalizar", "1-10", 61827, 555)
    for outro in (MZ([_atendimento(10, setor=SETOR_PASSAGEM)]), MZ([_atendimento(10, operador=97804)]), MZ([_atendimento(10, fechado=True)])):
        with pytest.raises(MktZapErro):
            _canal(outro).finalizar("5511999990000", 61827, 555)
        assert not any(c[0] == "finalizar" for c in outro.chamadas)


class CanalQueFinaliza(CanalFalso):
    def __init__(self, erro=None): super().__init__(); self.finalizou, self.erro = [], erro
    def finalizar(self, tel, status_id, usuario_id):
        if self.erro: raise RuntimeError(self.erro)
        self.finalizou.append((tel, status_id, usuario_id)); return {"protocolo": "1-10", "status_id": status_id}


def test_opt_out_finaliza_o_atendimento_com_o_motivo_da_clinica(orq, monkeypatch):
    conv = {"contato": "5511999990000", "id": "c1", "canal": "mktzap", "opt_out": True, "status": "Não quer (opt-out)"}
    monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_opt_out", {"ativo": True, "status_id": 61827, "usuario_id": 555})
    ref, cz = MagicMock(), CanalQueFinaliza()
    assert orq._finalizar_no_mktzap(ref, conv, cz) is True
    assert cz.finalizou == [("5511999990000", 61827, 555)]
    assert ref.set.call_args[0][0]["mktzap_finalizado_status_id"] == 61827
    # falha do MarketZap não derruba a resposta: fica anotada na conversa
    ref2 = MagicMock()
    assert orq._finalizar_no_mktzap(ref2, conv, CanalQueFinaliza(erro="HTTP 400")) is False
    assert "HTTP 400" in ref2.set.call_args[0][0]["mktzap_finalizar_erro"]


def test_opt_out_nao_finaliza_desligado_sem_usuario_nem_no_numero_antigo(orq, monkeypatch):
    conv = {"contato": "5511999990000", "id": "c1", "canal": "mktzap", "opt_out": True}
    for cfg_f in ({"ativo": False, "status_id": 61827, "usuario_id": 555}, {"ativo": True, "status_id": 61827, "usuario_id": None}, None):
        monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_opt_out", cfg_f)
        cz = CanalQueFinaliza()
        assert orq._finalizar_no_mktzap(MagicMock(), conv, cz) is False and cz.finalizou == []
    monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_opt_out", {"ativo": True, "status_id": 61827, "usuario_id": 555})
    assert orq._finalizar_no_mktzap(MagicMock(), conv, orq.meta.Meta.__new__(orq.meta.Meta)) is False   # número antigo (Meta): não há atendimento


def test_botao_nao_quero_despede_e_fecha_o_atendimento(orq, monkeypatch):
    monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_opt_out", {"ativo": True, "status_id": 61827, "usuario_id": 555})
    monkeypatch.setattr(orq, "_espelhar_lead", lambda conv: None)
    ref, cz = MagicMock(), CanalQueFinaliza()
    conv = {"contato": "5511999990000", "id": "c1", "canal": "mktzap", "nome": "Ana"}
    r = orq._responder_sair(ref, conv, cz)
    assert r["fluxo"] == "t1_sair" and conv["opt_out"] is True
    assert [e[0] for e in cz.enviados] == ["texto"] and cz.finalizou == [("5511999990000", 61827, 555)]   # despedida antes, fechamento depois


def test_regra_de_fechar_no_opt_out_esta_ligada_com_o_motivo_e_o_usuario_da_clinica():
    import yaml
    f = yaml.safe_load((config.RAIZ / "config" / "parametros.yaml").read_text(encoding="utf-8"))["mktzap"]["finalizar_opt_out"]
    assert f == {"ativo": True, "status_id": 61827, "usuario_id": 98758}   # "Insucesso", usuário "Celeste"


# ----------------------------------------------------------------- contato indicado (08/12/2026)
def _indicar(db, tel="5511999990000", **extra):
    from celeste.comum import indicacoes
    conv_mae = {"id": "mae", "contato": "5512988770000", "nome": "Marcilene", "canal": "mktzap"}
    d = indicacoes.registrar(db, conv_mae, tel, "Ana", "filha", "Queda há 2 anos; já passou por dermatologista; mora em São José dos Campos.")
    db.store["indicacoes"][d["telefone"]].update(extra)
    return d


def test_indicacao_normaliza_o_numero_e_recusa_o_invalido_e_o_do_proprio_lead():
    from celeste.comum import indicacoes
    assert indicacoes.normalizar("(11) 99999-0000") == "5511999990000"
    assert indicacoes.normalizar("+55 11 99999-0000") == "5511999990000"
    assert indicacoes.normalizar("9999-0000") is None and indicacoes.normalizar("") is None
    db = DB()
    with pytest.raises(ValueError):
        indicacoes.registrar(db, {"contato": "5511999990000"}, "123", "Ana", "filha", "x")
    with pytest.raises(ValueError):
        indicacoes.registrar(db, {"contato": "5511999990000"}, "11 99999-0000", "Ana", "filha", "x")   # o próprio número do lead
    d = indicacoes.registrar(db, {"id": "c9", "contato": "5512988770000", "nome": "Marcilene"}, "11 99999-0000", " Ana ", "filha", "resumo")
    assert db.store["indicacoes"]["5511999990000"]["indicado_por"] == {"conversa_id": "c9", "contato": "5512988770000", "nome": "Marcilene", "canal": "meta"}
    assert d["nome"] == "Ana" and d["usada"] is False and d["valida_ate"] > d["criado_em"]


def test_gateway_pessoa_indicada_que_escreve_no_oficial_cai_com_a_celeste_com_o_resumo(gw):
    """Caso real de 08/12/2026: a mãe ia passar o contato da Celeste para a filha agendar sozinha."""
    _indicar(gw.db)
    gw._processar(_ev(NUM_OFICIAL))
    (cid, conv), = gw.db.store["conversas"].items()
    assert gw.agendados == [cid]
    assert conv["canal"] == "mktzap" and conv["frente"] == "leads_perdidos" and conv["origem"] == "indicacao" and conv["teste"] is False
    assert conv["indicado_por"]["conversa_id"] == "mae" and conv["indicacao_relacao"] == "filha" and "dermatologista" in conv["indicacao_resumo"]
    assert gw.db.store["indicacoes"]["5511999990000"]["usada"] is True and gw.db.store["indicacoes"]["5511999990000"]["conversa_id"] == cid
    gw._processar(_ev(NUM_OFICIAL, wamid="wamid.2"))                       # a próxima mensagem dela segue na mesma conversa
    assert len(gw.db.store["conversas"]) == 1 and gw.agendados == [cid, cid]


def test_gateway_indicacao_usada_ou_vencida_nao_abre_conversa(gw):
    from datetime import timedelta
    _indicar(gw.db, usada=True)
    gw._processar(_ev(NUM_OFICIAL))
    assert not gw.db.store.get("conversas")
    _indicar(gw.db, valida_ate=datetime.now(timezone.utc) - timedelta(days=1))
    gw._processar(_ev(NUM_OFICIAL))
    assert not gw.db.store.get("conversas") and gw.agendados == []


def test_gateway_pessoa_indicada_no_numero_atual_tambem_cai_com_a_celeste(gw):
    _indicar(gw.db, tel="5511988887777")
    gw._processar(_ev(None, de="5511988887777"))
    (cid, conv), = gw.db.store["conversas"].items()
    assert conv.get("canal") is None and conv["frente"] == "leads_perdidos" and conv["origem"] == "indicacao"


def test_ferramenta_registrar_indicacao_grava_e_avisa_a_celeste_para_nao_escrever_primeiro():
    from celeste.comum import indicacoes
    from celeste.orquestrador import ferramentas_ia
    db, conv = DB(), {"id": "mae", "contato": "5512988770000", "nome": "Marcilene"}
    atualizado = {}
    ctx = ferramentas_ia.Contexto(conversa=conv, telefone=conv["contato"], tisaude=None, viacep=lambda c: {}, enviar_video=lambda v: "",
                                  avisar_recepcao=lambda m, r: None, atualizar=atualizado.update,
                                  gravar_indicacao=lambda dados: indicacoes.registrar(db, conv, **dados))
    r, erro = ferramentas_ia.executar("registrar_indicacao", {"nome": "Ana", "whatsapp": "12 99876-5432", "relacao": "filha",
                                                              "resumo": "Falhas no couro cabeludo; aplicação na dermatologista doeu."}, ctx)
    assert not erro and "Não escreva para o número indicado" in r
    assert db.store["indicacoes"]["5512998765432"]["indicado_por"]["conversa_id"] == "mae"
    assert atualizado["indicacoes_registradas"] == [{"telefone": "5512998765432", "nome": "Ana", "relacao": "filha"}]
    r, erro = ferramentas_ia.executar("registrar_indicacao", {"nome": "Ana", "whatsapp": "998", "relacao": "filha", "resumo": "x"}, ctx)
    assert erro and "inválido" in r


def test_contexto_da_pessoa_indicada_traz_quem_indicou_e_o_resumo():
    from celeste.orquestrador import prompt
    conv = {"nome": "Ana", "contato": "5511999990000", "frente": "leads_perdidos", "origem": "indicacao", "status": "Em conversa",
            "indicado_por": {"conversa_id": "mae", "nome": "Marcilene"}, "indicacao_relacao": "filha",
            "indicacao_resumo": "Falhas no couro cabeludo há 2 anos."}
    texto = prompt.contexto_lead(conv)
    assert "INDICAÇÃO" in texto and "filha de Marcilene" in texto and "Falhas no couro cabeludo há 2 anos." in texto
    assert "espontâneo" not in texto


def test_prompt_pede_o_contato_de_quem_vai_chamar_sozinho_e_a_ferramenta_existe():
    from celeste.orquestrador import ferramentas_ia, prompt
    assert "registrar_indicacao" in {f["name"] for f in ferramentas_ia.FERRAMENTAS}
    s = prompt.camadas_estaveis("leads_perdidos")
    s = s if isinstance(s, str) else " ".join(str(x) for x in s)
    assert "me passa o nome e o WhatsApp dela" in s and "registrar_indicacao" in s


def test_gateway_numero_da_equipe_nunca_abre_conversa(gw, monkeypatch):
    """09/12/2026 (clínica): número em mktzap.nunca_atender não abre conversa, mesmo em teste_espontaneo e numeros_teste."""
    from celeste.comum import config
    monkeypatch.setitem(config.parametros()["mktzap"], "teste_espontaneo", ["5511999990000"])
    monkeypatch.setitem(config.parametros()["mktzap"], "nunca_atender", ["5511999990000"])
    gw.db.store["config"] = {"atendimento": {"numeros_teste": ["5511999990000"]}}
    gw._processar(_ev(NUM_OFICIAL))
    assert gw.db.store.get("conversas", {}) == {} and gw.agendados == []


def test_consulta_ja_agendada_finaliza_com_motivo_proprio(orq, monkeypatch):
    # 10/12/2026 (caso Gabriel): consulta já marcada pelo familiar → atendimento fechado com o motivo de finalizar_ja_agendada
    conv = {"contato": "5511999990000", "id": "c1", "canal": "mktzap", "status": "Consulta já agendada"}
    monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_ja_agendada", {"ativo": True, "status_id": 75793})
    monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_opt_out", {"ativo": True, "status_id": 61827, "usuario_id": 555})
    ref, cz = MagicMock(), CanalQueFinaliza()
    assert orq._finalizar_no_mktzap(ref, conv, cz, "finalizar_ja_agendada", "consulta já agendada") is True
    assert cz.finalizou == [("5511999990000", 75793, 555)]   # usuário que assina vem do opt-out quando não informado
    nota = ref.collection.return_value.document.return_value.set.call_args[0][0]
    assert nota["direcao"] == "sistema" and "consulta já agendada" in nota["texto"]
    # 14/12/2026 (clínica): achou caro → fecha como "Insucesso"
    assert config.parametros()["mktzap"]["finalizar_achou_caro"] == {"ativo": True, "status_id": 61827, "usuario_id": 98758}
    assert config.parametros()["mktzap"]["finalizar_nao_e_lead"] == {"ativo": True, "status_id": 61827, "usuario_id": 98758}   # 16/12/2026
    assert orq._status_fora_do_perfil() == {"Está em outra clínica", "Mora em outro Estado"}
    assert config.parametros()["mktzap"]["finalizar_agendado"]["status_id"] == 61830   # Sucesso
    cz3 = CanalQueFinaliza()
    assert orq._finalizar_no_mktzap(MagicMock(), conv, cz3, "finalizar_achou_caro", "lead achou caro") is True
    monkeypatch.setitem(config.parametros()["mktzap"], "finalizar_ja_agendada", {"ativo": False, "status_id": 75793})
    assert orq._finalizar_no_mktzap(MagicMock(), conv, CanalQueFinaliza(), "finalizar_ja_agendada", "consulta já agendada") is False
