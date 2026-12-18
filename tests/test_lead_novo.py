# -*- coding: utf-8 -*-
"""Lead NOVO direto para a Celeste (14/12/2026): configuração, conferência, gateway, contexto e entrada na esteira. Sem rede."""
import importlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

from celeste.comum import config, lead_novo
from test_mktzap import DB, NUM_OFICIAL, _ev

AGORA = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _finais_0_a_4(monkeypatch):
    """Os testes daqui usam os finais 0 a 4 (regra até 16/12/2026). Desde 17/12/2026 a Celeste tem 0 a 9 (`escopo_finais_agenda`),
    conferido em test_passagem; aqui a lista fica fixa para o resultado não depender do dia em que o teste roda."""
    monkeypatch.setattr(lead_novo, "finais", lambda: {0, 1, 2, 3, 4})


@pytest.fixture
def ligado(monkeypatch):
    c = dict(config.parametros()["mktzap"]["novos_leads"], ativo=True, somente_numeros=[])
    monkeypatch.setitem(config.parametros()["mktzap"], "novos_leads", c)
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", [])
    return c


def test_vem_desligado_e_sem_piloto_aberto():
    c = config.parametros()["mktzap"]["novos_leads"]
    assert c["setores_entrada"] == [32139]
    # 14/12/2026: aberto para os finais da Celeste (OK da clínica depois do ensaio)
    assert c["ativo"] is True and c["somente_numeros"] == [] and c["ensaio_numeros"] == ["5511999405671"]
    assert lead_novo.candidato("5511988880001") and not lead_novo.candidato("5511988880007")


def test_candidato_segue_os_finais_da_celeste_e_nunca_a_lista_de_teste(ligado):
    assert lead_novo.finais() == {0, 1, 2, 3, 4}
    assert all(lead_novo.candidato(f"551198888000{f}") for f in range(5))
    assert not any(lead_novo.candidato(f"551198888000{f}") for f in range(5, 10))
    assert not lead_novo.candidato("5511988880001", {"5511988880001"})   # número de teste (pode ser da equipe) nunca vira lead novo
    assert not lead_novo.candidato("4915112345670")                      # só celular brasileiro
    assert lead_novo.candidato("5511999405671") and lead_novo.e_ensaio("5511999405671")   # ensaio: o número do responsável
    ligado["somente_numeros"] = ["5511988880002"]
    assert lead_novo.candidato("5511988880002") and not lead_novo.candidato("5511988880001")


def _h(**k):
    return {"id": 9, "protocol": "p1", "sector_id": 32139, "closed_at": None, "contact_id": "c1", "operator_assigned_id": None, **k}


def test_avaliar_so_aceita_primeiro_atendimento_sem_resposta_da_equipe(ligado):
    lead = [{"quem": "lead"}, {"quem": "automatica"}]
    assert lead_novo.avaliar(_h(), lead, [], [], AGORA) == (True, "")
    assert lead_novo.avaliar(_h(operator_assigned_id=76120), lead, [], [], AGORA)[0]         # distribuído, mas ninguém respondeu
    assert not lead_novo.avaliar(None, [], [], [], AGORA)[0]
    assert not lead_novo.avaliar(_h(closed_at="2026-12-15"), lead, [], [], AGORA)[0]
    assert "protegido" in lead_novo.avaliar(_h(sector_id=34184), lead, [], [], AGORA)[1]      # Médicos
    assert "fora do setor de entrada" in lead_novo.avaliar(_h(sector_id=38306), lead, [], [], AGORA)[1]
    assert "equipe" in lead_novo.avaliar(_h(), lead + [{"quem": "atendente"}], [], [], AGORA)[1]
    assert "antes" in lead_novo.avaliar(_h(), lead, [{"id": 3}], [], AGORA)[1]               # contato antigo não é lead novo
    assert "paciente" in lead_novo.avaliar(_h(), lead, [], [{"id": 77}], AGORA)[1]
    assert lead_novo.avaliar(_h(), lead, [{"id": 3}], [{"id": 77}], AGORA, ensaio=True)[0]   # ensaio ignora histórico e cadastro
    assert not lead_novo.avaliar(_h(), lead + [{"quem": "atendente"}], [], [], AGORA, ensaio=True)[0]   # mas nunca corta a equipe


def test_esteira_continua_na_conversa_do_lead_novo():
    conv = {"status": "Em conversa", "ultima_msg_lead_em": AGORA - timedelta(hours=2)}
    campos, pulo = lead_novo.ao_entrar_na_esteira("c1", conv, AGORA)
    assert pulo == "lead_novo_em_conversa" and campos == {"conversa_id": "c1", "canal_esteira": "mktzap", "lead_novo": True}
    campos, pulo = lead_novo.ao_entrar_na_esteira("c1", dict(conv, ultima_msg_lead_em=AGORA - timedelta(hours=30)), AGORA)
    assert pulo is None and "status_ia" not in campos          # parou de responder: segue para o T1, na mesma conversa
    campos, pulo = lead_novo.ao_entrar_na_esteira("c1", {"status": "Achou caro", "ultima_msg_lead_em": AGORA - timedelta(hours=30)}, AGORA)
    assert pulo == "lead_novo_com_desfecho" and campos["status_ia"] == "Achou caro" and campos["ultima_msg_lead_em"]
    campos, pulo = lead_novo.ao_entrar_na_esteira("c1", {"status": "Em conversa", "opt_out": True}, AGORA)
    assert pulo == "lead_novo_opt_out" and campos["opt_out"] is True


# ----------------------------------------------------------------- gateway
@pytest.fixture
def gw(monkeypatch, ligado):
    import google.cloud.firestore as fs
    monkeypatch.setattr(fs, "Client", lambda **k: DB())
    sys.modules.pop("celeste.gateway.app", None)
    g = importlib.import_module("celeste.gateway.app")
    monkeypatch.setattr(g, "db", DB())
    g.tarefas = []
    monkeypatch.setattr(g, "_agendar_tarefa", lambda caminho, corpo, espera: g.tarefas.append((caminho, corpo)))
    g.db.store["config"] = {"atendimento": {"numeros_teste": ["5511977770001"]}}
    return g


def test_gateway_guarda_a_mensagem_do_desconhecido_e_chama_a_conferencia(gw):
    gw._processar(_ev(NUM_OFICIAL, de="5511988880003", wamid="w1"))
    tri = gw.db.store[lead_novo.COLECAO]["5511988880003"]
    assert tri["decisao"] == "pendente" and [e["wamid"] for e in tri["eventos"]] == ["w1"] and tri["eventos"][0]["texto"] == "oi"
    assert gw.tarefas == [("/novo-lead", {"telefone": "5511988880003"})]
    assert not gw.db.store.get("conversas")                       # o gateway não cria conversa nem mexe no atendimento
    gw._processar(_ev(NUM_OFICIAL, de="5511988880003", wamid="w2"))
    gw._processar(_ev(NUM_OFICIAL, de="5511988880003", wamid="w2"))   # webhook repetido
    assert [e["wamid"] for e in gw.db.store[lead_novo.COLECAO]["5511988880003"]["eventos"]] == ["w1", "w2"]


def test_gateway_nao_trata_como_lead_novo_quem_nao_e(gw):
    gw.db.store["leads"] = {"5511988880001": {"passo": 0}}                         # já é lead da base (perdido)
    gw.db.store["conversas"] = {"x": {"contato": "5511988880002", "aberta": False, "canal": "meta", "status": "Encaminhado à recepção"}}
    gw.db.store[lead_novo.COLECAO] = {"5511988880004": {"decisao": "recusado", "ate": datetime.now(timezone.utc) + timedelta(hours=3)}}
    for de in ("5511988880001", "5511988880002", "5511988880004", "5511988880007", "5511977770001", "5511980567117"):
        gw._processar(_ev(NUM_OFICIAL, de=de, wamid=f"w{de}"))                     # final 7, número de teste e equipe (nunca_atender) também ficam fora
    assert gw.tarefas == [] and set(gw.db.store[lead_novo.COLECAO]) == {"5511988880004"}
    gw.db.store[lead_novo.COLECAO]["5511988880004"]["ate"] = datetime.now(timezone.utc) - timedelta(minutes=1)
    gw._processar(_ev(NUM_OFICIAL, de="5511988880004", wamid="w9"))                # recusa vencida: confere de novo
    assert gw.tarefas == [("/novo-lead", {"telefone": "5511988880004"})]


def test_gateway_desligado_ignora(gw, monkeypatch):
    monkeypatch.setitem(config.parametros()["mktzap"]["novos_leads"], "ativo", False)
    gw._processar(_ev(NUM_OFICIAL, de="5511988880003", wamid="w1"))
    assert gw.tarefas == [] and not gw.db.store.get(lead_novo.COLECAO)


def test_gateway_lead_novo_que_volta_depois_de_a_conversa_fechar_continua_com_a_celeste(gw):
    antigo = datetime.now(timezone.utc) - timedelta(days=3)
    gw.db.store["conversas"] = {"c1": {"contato": "5511988880003", "aberta": False, "canal": "mktzap", "lead_novo": True,
                                       "status": "Sem resposta (conversa)", "criado_em": antigo, "ultima_msg_celeste_em": antigo}}
    monkeypatch_debounce = []
    gw._agendar_debounce = lambda cid, tipo: monkeypatch_debounce.append(cid)
    gw._processar(_ev(NUM_OFICIAL, de="5511988880003", wamid="w1"))
    assert gw.db.store["conversas"]["c1"]["aberta"] is True and monkeypatch_debounce == ["c1"] and gw.tarefas == []


# ----------------------------------------------------------------- contexto e funil
def test_contexto_avisa_lead_novo_so_enquanto_nao_ha_template():
    from celeste.orquestrador import prompt
    conv = {"nome": "Paula", "contato": "5511988880003", "frente": "leads_perdidos", "origem": "lead_novo", "lead_novo": True,
            "lead_novo_em": AGORA, "canal": "mktzap"}
    ctx = prompt.contexto_lead(conv)
    assert "LEAD NOVO: primeiro contato com a clínica" in ctx and "15/12 às 00h00" in ctx
    assert "LEAD NOVO" not in prompt.contexto_lead(dict(conv, ultimo_template_em=AGORA, template_origem="T1"))   # virou lead perdido: T1 enviado
    assert "LEAD NOVO" not in prompt.contexto_lead(dict(conv, lead_novo=False))


def test_prompt_tem_a_regra_do_lead_novo_e_os_exemplos():
    from celeste.orquestrador import prompt
    prompt.camadas_estaveis.cache_clear() if hasattr(prompt.camadas_estaveis, "cache_clear") else None
    texto = prompt.camadas_estaveis("leads_perdidos")
    assert "Lead novo (decisão da clínica, 14/12/2026)" in texto and "acabou de chegar" in texto
    assert "Exemplo 66" in texto and "Exemplo 67" in texto and "Exemplo 68" in texto
    assert "roteiro da recepção" not in texto.lower() and "Você se identifica com alguma dessas imagens" not in texto


def test_funil_poe_a_consulta_do_lead_novo_e_do_retorno_combinado_na_coluna_t1():
    """14/12/2026 (noite, clínica): a tabela do Power BI só mostra T1–T3; lead novo e template de fora da esteira vão para a T1."""
    from pathlib import Path
    sql = (Path(config.RAIZ) / "src" / "celeste" / "jobs" / "sql" / "vw_funil_templates.sql").read_text(encoding="utf-8")
    assert "'T1', 1, IF(ln.contato IS NOT NULL, 'Lead novo', 'Sem template')" in sql
    assert "marcou AND etapa_ordem BETWEEN 4 AND 97 AND data_marcacao >= DATE '2026-12-01'" in sql   # out/nov como publicados
    assert "FALSE AS disponibilizado, FALSE AS chamado" in sql.split("FROM marcado")[1]              # a linha nova não conta como chamado
    assert "c.lead_novo = TRUE AND NOT COALESCE(c.teste, FALSE)" in sql
    assert "-- 18/12/2026: lead novo SEM marcação fora de template" in sql and "ln.primeira_celeste_em IS NOT NULL" in sql   # 18/12: lead novo é chamado no funil
    from celeste.jobs import espelho
    assert espelho.COLUNAS_GARANTIDAS["conversas"]["lead_novo"] == "BOOL"


# ----------------------------------------------------------------- orquestrador (/novo-lead)
class _MzFalso:
    def __init__(self, msgs, outros): self._m, self._o = msgs, outros
    def mensagens(self, hid, desde=None): return self._m
    def atendimentos(self, **k): return self._o


class _CanalFalso:
    def __init__(self, h, msgs=(), outros=()):
        self.atendimento, self._h, self.mz, self.moveu = None, h, _MzFalso(list(msgs), list(outros)), False
    def localizar_atendimento(self, tel, contact_id=None, tentativas=1):
        self.atendimento = self._h
        return self._h
    def campos_conversa(self): return {"canal": "mktzap", "mktzap_history_id": (self._h or {}).get("id"), "mktzap_setor_id": (self._h or {}).get("sector_id")}
    def trazer_para_celeste(self, *a, **k): self.moveu = True


@pytest.fixture
def orq(monkeypatch, ligado):
    from unittest.mock import MagicMock
    import google.cloud.firestore as fs
    monkeypatch.setattr(fs, "Client", lambda **k: MagicMock())   # como nos outros testes: o módulo pode ser importado aqui pela 1ª vez
    from celeste.orquestrador import app as o
    monkeypatch.setattr(o, "db", DB())
    o.respondidas = []
    monkeypatch.setattr(o, "responder", lambda p: o.respondidas.append(p.conversa_id) or {"ok": True})
    monkeypatch.setattr(o, "_svc", lambda: (None, None, type("T", (), {"listar_por_celular": staticmethod(lambda c: o.pacientes)})()))
    monkeypatch.setattr("celeste.jobs.passagem.normalizar", lambda msgs: msgs)
    o.pacientes = []

    def reservar(tref):   # a transação do Firestore, sem o Firestore
        from datetime import datetime, timezone
        tri = tref.get().to_dict() or {}
        if not lead_novo.pode_conferir(tri, datetime.now(timezone.utc)):
            return None
        tref.set({"conferindo_desde": datetime.now(timezone.utc)}, merge=True)
        return tri
    monkeypatch.setattr(o, "_reservar_triagem", reservar)
    return o


def test_duas_tarefas_ao_mesmo_tempo_so_uma_confere(orq, monkeypatch):
    """14/12/2026 (final 3231): o lead mandou "Olá bom dia" e "Td bom" em 2 s; as duas tarefas criaram uma conversa cada."""
    from datetime import datetime, timedelta, timezone
    agora = datetime.now(timezone.utc)
    assert lead_novo.pode_conferir({"decisao": "pendente"}, agora)
    assert not lead_novo.pode_conferir({"decisao": "pendente", "conferindo_desde": agora - timedelta(seconds=5)}, agora)
    assert lead_novo.pode_conferir({"decisao": "pendente", "conferindo_desde": agora - timedelta(minutes=4)}, agora)   # tarefa que morreu
    assert not lead_novo.pode_conferir({"decisao": "aceito"}, agora) and not lead_novo.pode_conferir({}, agora)
    tel = _triagem(orq)
    orq.db.store[lead_novo.COLECAO][tel]["conferindo_desde"] = agora   # a 1ª tarefa ainda está conferindo
    assert orq.novo_lead(orq.PedidoLeadNovo(telefone=tel))["ignorado"] and not orq.db.store.get("conversas")
    c = _CanalFalso(None)
    c.localizar_atendimento = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("MarketZap fora do ar"))
    monkeypatch.setattr(orq.canal, "CanalMktZap", lambda conv=None, **k: c)
    orq.db.store[lead_novo.COLECAO][tel]["conferindo_desde"] = None
    with pytest.raises(Exception):
        orq.novo_lead(orq.PedidoLeadNovo(telefone=tel))
    assert orq.db.store[lead_novo.COLECAO][tel]["conferindo_desde"] is None   # falhou: solta a reserva para a fila tentar de novo


def _triagem(o, tel="5511988880003"):
    ev = lead_novo.evento_para_guardar(_ev(NUM_OFICIAL, de=tel, wamid="w1"))
    o.db.store[lead_novo.COLECAO] = {tel: {"telefone": tel, "nome": "Paula", "decisao": "pendente", "eventos": [ev]}}
    return tel


def test_orquestrador_aceita_o_lead_novo_cria_a_conversa_e_chama_a_resposta(orq, monkeypatch):
    tel = _triagem(orq)
    c = _CanalFalso(_h(), msgs=[{"quem": "lead"}, {"quem": "automatica"}])
    monkeypatch.setattr(orq.canal, "CanalMktZap", lambda conv=None, **k: c)
    r = orq.novo_lead(orq.PedidoLeadNovo(telefone=tel))
    assert r["lead_novo"] is True and orq.respondidas == [r["conversa_id"]]
    conv = orq.db.store["conversas"][r["conversa_id"]]
    assert conv["lead_novo"] is True and conv["origem"] == "lead_novo" and conv["frente"] == "leads_perdidos" and conv["canal"] == "mktzap"
    assert conv["teste"] is False and conv["mktzap_setor_entrada"] == 32139 and conv["pendente_resposta"] is True
    assert orq._liberada(conv)                                           # produção: a Celeste responde mesmo sem o lead estar na base
    assert list(orq.db.store[f"conversas/{r['conversa_id']}/mensagens"]) == ["w1"]
    assert orq.db.store[lead_novo.COLECAO][tel]["decisao"] == "aceito"
    assert c.moveu is False                                              # quem move o atendimento é a resposta (caminho de sempre), não a triagem
    assert orq.novo_lead(orq.PedidoLeadNovo(telefone=tel))["ignorado"]   # tarefa repetida não cria segunda conversa


@pytest.mark.parametrize("h,msgs,outros,pacientes,trecho", [
    (_h(), [{"quem": "lead"}, {"quem": "atendente"}], [], [], "equipe"),
    (_h(), [{"quem": "lead"}], [{"id": 3}], [], "antes"),
    (_h(), [{"quem": "lead"}], [], [{"id": 77}], "paciente"),
    (_h(sector_id=32140), [{"quem": "lead"}], [], [], "protegido"),
    (None, [], [], [], "sem atendimento"),
])
def test_orquestrador_recusa_quem_nao_e_lead_novo_sem_tocar_em_nada(orq, monkeypatch, h, msgs, outros, pacientes, trecho):
    tel = _triagem(orq)
    orq.pacientes = pacientes
    c = _CanalFalso(h, msgs=msgs, outros=[_h()] + outros if h else [])   # a API devolve também o próprio atendimento
    monkeypatch.setattr(orq.canal, "CanalMktZap", lambda conv=None, **k: c)
    r = orq.novo_lead(orq.PedidoLeadNovo(telefone=tel))
    tri = orq.db.store[lead_novo.COLECAO][tel]
    assert r["lead_novo"] is False and trecho in r["motivo"] and tri["decisao"] == "recusado" and tri["ate"] > datetime.now(timezone.utc)
    assert not orq.db.store.get("conversas") and orq.respondidas == [] and c.moveu is False


def test_orquestrador_desligado_nao_faz_nada(orq, monkeypatch):
    monkeypatch.setitem(config.parametros()["mktzap"]["novos_leads"], "ativo", False)
    tel = _triagem(orq)
    assert orq.novo_lead(orq.PedidoLeadNovo(telefone=tel))["ignorado"] and not orq.db.store.get("conversas")


def test_gateway_numero_de_ensaio_entra_como_lead_novo_mesmo_com_historico(gw):
    tel = "5511999405671"
    gw.db.store["leads"] = {tel: {"elegivel": True, "passo": 2, "canal_esteira": "mktzap"}}
    gw.db.store["conversas"] = {"velha": {"contato": tel, "aberta": True, "canal": "mktzap", "teste": True, "status": "Em conversa"}}
    gw.db.store[lead_novo.COLECAO] = {tel: {"decisao": "recusado", "ate": datetime.now(timezone.utc) + timedelta(hours=3)}}
    gw._processar(_ev(NUM_OFICIAL, de=tel, wamid="w1"))
    assert gw.tarefas == [("/novo-lead", {"telefone": tel})] and not gw.db.store.get("conversas/velha/mensagens")
    gw.db.store["conversas"]["nova"] = {"contato": tel, "aberta": True, "canal": "mktzap", "teste": True, "lead_novo": True}
    gw.db.store["conversas"]["velha"]["aberta"] = False
    chamadas = []
    gw._agendar_debounce = lambda cid, tipo: chamadas.append(cid)
    gw._processar(_ev(NUM_OFICIAL, de=tel, wamid="w2"))          # ensaio em curso: a 2ª mensagem vai para a conversa de lead novo
    assert chamadas == ["nova"] and len(gw.tarefas) == 1


def test_webhook_com_contato_sem_wa_id_nao_derruba_o_gateway():
    from celeste.ferramentas import meta
    v = {"metadata": {"phone_number_id": NUM_OFICIAL}, "contacts": [{"user_id": "BR.abc", "profile": {"name": "X"}}, {"wa_id": "5511988880003", "profile": {"name": "Ana"}}],
         "messages": [{"id": "w0", "type": "text", "text": {"body": "oi"}, "from_user_id": "BR.abc", "timestamp": "1795600000"},
                      {"id": "w1", "from": "5511988880003", "type": "text", "text": {"body": "oi"}, "timestamp": "1795600000"}]}
    evs = meta.normalizar_webhook({"entry": [{"changes": [{"value": v}]}]})
    assert [(e["wamid"], e["nome"]) for e in evs] == [("w1", "Ana")]
