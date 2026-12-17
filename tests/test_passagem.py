# -*- coding: utf-8 -*-
"""Rotina nova dos Leads Perdidos no número oficial (07/12/2026): rodadas das 11h e das 20h, divisão do estoque no primeiro dia,
troca de canal da esteira, trava do teste e a passagem recepção → Celeste (TI Saúde, conversa da recepção, triagem). Sem rede."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from celeste.comum import config
from celeste.jobs import base_leads, disparos, passagem

SP = ZoneInfo("America/Sao_Paulo")
AGORA = datetime(2026, 12, 8, 14, 5, tzinfo=timezone.utc)   # terça, 11h05 em São Paulo


# ----------------------------------------------------------------- base e rodadas
def test_base_vem_da_segmentacao_so_com_os_finais_da_celeste():
    p = config.parametros()["leads_perdidos"]
    assert p["fonte"]["origem"] == "segmentacao" and p["escopo_finais"] == [0, 1, 2, 3, 4]   # 14/12/2026 (clínica): entrou o final 4
    sql = base_leads.sql_base_segmentacao(p)
    assert "vw_leads_perdidos_segmentacao" in sql and "responsavel = 'Celeste'" in sql
    assert "mktzap_history_id" in sql and "mktzap_protocolo" in sql
    antes = dict(p, escopo_finais_agenda={})   # até 16/12/2026: finais 0 a 4
    assert base_leads.no_escopo("5511999990003", antes) and base_leads.no_escopo("5511999990004", antes) and not base_leads.no_escopo("5511999990005", antes)
    assert base_leads.no_escopo("5511999990009", dict(p, escopo_finais=[], escopo_finais_agenda={}))   # sem escopo = todos
    assert config.escopo_finais(dict(p, escopo_finais_agenda={})) == [0, 1, 2, 3, 4]
    # 16/12/2026 (clínica): 0 a 9 a partir de 17/12/2026; até 16/12 continuam 0 a 4
    from datetime import date
    assert config.escopo_finais(p, date(2026, 12, 16)) == [0, 1, 2, 3, 4]
    assert config.escopo_finais(p, date(2026, 12, 17)) == list(range(10)) and config.escopo_finais(p, date(2027, 1, 11)) == list(range(10))
    assert not base_leads.no_escopo(None, p)


def test_rodadas_das_10h_e_das_19h30_todos_os_dias():
    d = config.parametros()["disparos"]
    assert d["canal"] == "mktzap" and d["rodadas"] == [10, "19:30"]   # 17/12/2026: manhã às 10h (era 11h). 10/12/2026: noite às 19h30 (era 20h)
    assert disparos.rodada_atual(datetime(2026, 12, 8, 10, 0, tzinfo=SP), d) == 10
    assert disparos.rodada_atual(datetime(2026, 12, 8, 12, 50, tzinfo=SP), d) == 10
    assert disparos.rodada_atual(datetime(2026, 12, 8, 16, 0, tzinfo=SP), d) is None   # 16/12/2026: manhã até as 16h
    assert disparos.rodada_atual(datetime(2026, 12, 8, 19, 20, tzinfo=SP), d) is None   # o Scheduler chama às 19h00–19h20: recusado
    assert disparos.rodada_atual(datetime(2026, 12, 8, 19, 30, tzinfo=SP), d) == 19
    assert disparos.rodada_atual(datetime(2026, 12, 13, 21, 50, tzinfo=SP), d) == 19   # domingo, última passada
    assert disparos.rodada_atual(datetime(2026, 12, 13, 22, 0, tzinfo=SP), d) is None
    antigo = dict(d, rodadas=[11, 20], rodada_duracao_horas=2)
    assert disparos.rodada_atual(datetime(2026, 12, 13, 21, 10, tzinfo=SP), antigo) == 20


def test_so_o_estoque_do_primeiro_dia_e_dividido_por_final():
    d = dict(config.parametros()["disparos"], rodadas=[11, 20], rodada_duracao_horas=2)   # como era em 08/12/2026
    assert disparos.finais_da_rodada(datetime(2026, 12, 8, 11, 5, tzinfo=SP), d) == {0, 1}
    assert disparos.finais_da_rodada(datetime(2026, 12, 8, 20, 5, tzinfo=SP), d) == {2, 3}
    assert disparos.finais_da_rodada(datetime(2026, 12, 9, 11, 5, tzinfo=SP), d) is None    # do segundo dia em diante: sem divisão
    assert disparos.finais_da_rodada(datetime(2026, 12, 8, 17, 0, tzinfo=SP), d) is None    # fora de rodada
    # estoque = já tinha 24 h quando a primeira rodada do dia começou; quem completa as 24 h depois vai na rodada seguinte, com qualquer final
    as20 = datetime(2026, 12, 8, 20, 5, tzinfo=SP)
    assert disparos.no_estoque({"lead_created_at": datetime(2026, 12, 6, 15, 0, tzinfo=SP)}, as20, d)
    assert not disparos.no_estoque({"lead_created_at": datetime(2026, 12, 7, 15, 0, tzinfo=SP)}, as20, d)
    assert disparos.no_estoque({}, as20, d)


def _lead(**k):
    base = {"elegivel": True, "opt_out": False, "status_ia": "Não contatado", "passo": 0, "ultimo_template_em": None, "celular": "5511999990001"}
    base.update(k)
    return base


def test_quem_estava_na_esteira_do_numero_antigo_recomeca_pelo_primeiro_contato_no_oficial():
    antigo = _lead(status_ia="Template enviado (2°)", passo=2, ciclos=1, canal_esteira=None, ultimo_template_em=AGORA - timedelta(days=2))
    r = disparos.decidir(antigo, AGORA)
    assert r.template == "T1" and r.novo_passo == 1 and r.novo_ciclo == 2 and r.motivo.startswith("passo 1 ") and "mktzap" in r.motivo
    assert disparos.decidir(dict(antigo, ultimo_template_em=AGORA - timedelta(hours=10)), AGORA) is None      # intervalo mínimo de 1 dia
    assert disparos.decidir(dict(antigo, respondeu_em=AGORA - timedelta(days=1)), AGORA) is None              # respondeu no número antigo: fora da esteira
    assert disparos.decidir(dict(antigo, opt_out=True), AGORA) is None
    # já no número oficial: cadência normal (T2 um dia depois do T1)
    novo = _lead(status_ia="Template enviado (1°)", passo=1, canal_esteira="mktzap", ultimo_template_em=AGORA - timedelta(days=1))
    assert disparos.decidir(novo, AGORA).template == "T2"
    assert disparos.decidir(_lead(), AGORA).motivo.startswith("passo 1 ")                                      # lead novo


def test_trava_do_teste_vale_para_todo_template_no_numero_oficial(monkeypatch):
    from celeste.ferramentas import canal
    from celeste.ferramentas.mktzap import MktZapErro
    assert config.parametros()["mktzap"]["somente_numeros"] == []                  # 08/12/2026: piloto liberado, sem trava
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", ["5511999405671"])   # com a trava (como ficou até 08/12)
    assert canal.fora_do_teste("5511988887777") and not canal.fora_do_teste("5511999405671")
    assert not canal.fora_do_teste("551199405671")                                 # mesma linha, grafia sem o 9
    mz = MagicMock()
    cz = canal.CanalMktZap({}, mz=mz, leitor_meta=MagicMock(), dormir=lambda s: None)
    with pytest.raises(MktZapErro):
        cz.enviar_template("5511988887777", "celeste_1_atendimento_em_aberto", ["Ana"])
    mz.enviar_hsm.assert_not_called()
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", [])
    assert not canal.fora_do_teste("5511988887777")                                # lista vazia = produção


def test_de_para_dos_templates_no_numero_oficial():
    from celeste.ferramentas import canal
    cz = canal.CanalMktZap({}, mz=MagicMock(), leitor_meta=MagicMock())
    assert cz.nome_no_mktzap("retomada_conversa_em_aberto") == "celeste_5_retomada_conversa_em_aberto"
    assert cz.nome_no_mktzap("retorno_combinado") == "celeste_6_retorno_combinado"
    assert cz.nome_no_mktzap("consulta_48_horas") == "celeste_7_consulta_48_horas"
    assert cz.nome_no_mktzap("celeste_1_atendimento_em_aberto") == "celeste_1_atendimento_em_aberto"
    usados = set(config.parametros()["disparos"]["templates"].values()) | {x["nome"] for x in config.parametros()["templates_consulta"].values()}
    assert set(config.parametros()["mktzap"]["templates"]) <= usados | {"retomada_conversa_em_aberto"}


# ----------------------------------------------------------------- conversa da recepção
def _msg(id_, quando, texto, operador=False, auto=False, user=None, tipo="text", hsm=False, legenda=None):
    meta = {"type": tipo}
    if hsm:
        meta["hsm"] = {"id": 1}
    if legenda:
        meta["caption"] = legenda
    return {"id": id_, "created_at": quando.isoformat().replace("+00:00", "Z"), "message": json.dumps(texto), "is_json": True,
            "sent_by_operator": operador, "sent_by_auto": auto, "user_id": user, "metadata": json.dumps(meta)}


def test_normalizar_separa_lead_atendente_e_automatica():
    t0 = AGORA - timedelta(hours=5)
    ms = passagem.normalizar([
        _msg(3, t0 + timedelta(minutes=2), "Oi! Sou da recepção", operador=True, user=91826),
        _msg(1, t0, "Olá, quero saber o valor"),
        _msg(2, t0 + timedelta(minutes=1), "Bem-vindo à clínica", operador=True, auto=True),
        _msg(4, t0 + timedelta(minutes=3), "", tipo="voice"),
        _msg(5, t0 + timedelta(minutes=4), "Temos uma novidade", operador=True, hsm=True),
        _msg(6, t0 + timedelta(minutes=5), "", tipo="image", legenda="meu exame"),
    ])
    assert [m["id"] for m in ms] == [1, 2, 3, 4, 5, 6]
    assert [m["quem"] for m in ms] == ["lead", "automatica", "atendente", "lead", "automatica", "lead"]
    assert ms[3]["texto"] == "[áudio]" and ms[4]["texto"].startswith("[template] ") and ms[5]["texto"] == "[imagem] meu exame"
    linhas = passagem.transcricao(ms).split("\n")
    assert "LEAD: Olá, quero saber o valor" in linhas[0] and "ATENDENTE:" in linhas[2] and "AUTOMÁTICA:" in linhas[1]


def test_estado_janela_de_24h_e_conversa_ao_vivo():
    ms = passagem.normalizar([_msg(1, AGORA - timedelta(hours=30), "oi"), _msg(2, AGORA - timedelta(hours=3), "e o valor?"),
                              _msg(3, AGORA - timedelta(minutes=50), "R$ 800", operador=True, user=1)])
    e = passagem.Estado({"id": 9, "closed_at": None}, ms)
    assert e.aberto and e.janela_aberta(AGORA) and not e.ao_vivo(AGORA, 30) and e.ao_vivo(AGORA, 60) and e.teve_atendente()
    assert not passagem.Estado({"id": 9, "closed_at": "2026-12-07T10:00:00.000Z"}, ms).aberto
    velho = passagem.Estado({"id": 9, "closed_at": None}, ms[:1])
    assert not velho.janela_aberta(AGORA) and not velho.teve_atendente()
    assert not passagem.Estado().aberto and passagem.Estado().ultima_em is None


# ----------------------------------------------------------------- triagem
def _cliente(texto):
    c = MagicMock()
    c.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(text=texto)],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    return c


def test_triagem_sem_conversa_nao_chama_o_modelo():
    c = _cliente("{}")
    ms = passagem.normalizar([_msg(1, AGORA - timedelta(days=2), "Bem-vindo", operador=True, auto=True)])
    r = passagem.triar(c, ms, AGORA)
    assert r["assumir"] is True and r["motivo"] == "sem_conversa" and r["custo_usd"] == 0.0
    c.messages.create.assert_not_called()
    assert passagem.triar(c, [], AGORA)["assumir"] is True


def test_triagem_le_a_conversa_e_devolve_decisao_resumo_e_custo():
    ms = passagem.normalizar([_msg(1, AGORA - timedelta(days=2), "quanto custa?"), _msg(2, AGORA - timedelta(days=2), "R$ 800", operador=True, user=7)])
    c = _cliente('Segue: {"assumir": true, "motivo": "lead_em_aberto", "resumo": "Perguntou o valor e parou.", "pendencia": "Vez do lead.", "nome_atendente": "Bia"}')
    r = passagem.triar(c, ms, AGORA)
    assert r["assumir"] is True and r["motivo"] == "lead_em_aberto" and r["nome_atendente"] == "Bia" and r["mensagens"] == 2
    assert r["custo_usd"] == pytest.approx(1000 * 0.1 / 1e6 + 100 * 0.5 / 1e6)          # Haiku 5.5: frações de centavo
    kw = c.messages.create.call_args.kwargs
    assert kw["model"] == "claude-haiku-5-5" and kw["thinking"] == {"type": "disabled"} and "quanto custa?" in kw["messages"][0]["content"]
    nao = passagem.triar(_cliente('{"assumir": false, "motivo": "ja_paciente", "resumo": "Paciente em tratamento.", "pendencia": "", "nome_atendente": null}'), ms, AGORA)
    assert nao["assumir"] is False and nao["motivo"] == "ja_paciente" and nao["nome_atendente"] is None


def test_triagem_com_falha_fica_pendente():
    ms = passagem.normalizar([_msg(1, AGORA - timedelta(days=2), "quanto custa?")])
    assert passagem.triar(_cliente("não sei"), ms, AGORA)["assumir"] is None
    c = MagicMock(); c.messages.create.side_effect = RuntimeError("fora do ar")
    r = passagem.triar(c, ms, AGORA)
    assert r["assumir"] is None and "RuntimeError" in r["erro"]


def test_triagem_guardada_vale_ate_chegar_mensagem_nova():
    ms = passagem.normalizar([_msg(1, AGORA - timedelta(hours=3), "oi")])
    e = passagem.Estado({"id": 1}, ms)
    assert passagem.triagem_vale({"assumir": True, "ultima_msg_em": ms[-1]["em"]}, e)
    assert not passagem.triagem_vale({"assumir": True, "ultima_msg_em": ms[-1]["em"] - timedelta(minutes=1)}, e)
    assert not passagem.triagem_vale({"assumir": None, "ultima_msg_em": ms[-1]["em"]}, e) and not passagem.triagem_vale(None, e)


# ----------------------------------------------------------------- decisão por lead
class MZ:
    def __init__(self, atendimento=None, mensagens=None):
        self.a, self.m = atendimento, mensagens or []

    def atendimentos(self, protocolo=None, **k):
        return [self.a] if self.a else []

    def mensagens(self, history_id, desde=None):
        return self.m


SIM = '{"assumir": true, "motivo": "lead_em_aberto", "resumo": "Quer consulta para queda; recebeu o valor.", "pendencia": "Ficou de ver a agenda.", "nome_atendente": "Bia"}'
LEAD = {"celular": "5511999990001", "nome": "Ana", "mktzap_protocolo": "1-10", "mktzap_history_id": 10}


def _avaliar(mz, cliente=None, agendados=None, ts=None, lead=None):
    return passagem.avaliar(lead or LEAD, AGORA, mz=mz, ts=ts or MagicMock(), agendados=agendados, cliente=cliente or _cliente(SIM))


def test_quem_ja_tem_consulta_marcada_no_tisaude_nao_e_abordado():
    ts = MagicMock(); ts.listar_por_celular.return_value = [{"id": "6800"}, {"id": 12}]
    av = _avaliar(MZ(), agendados={12, 99}, ts=ts)
    assert av.acao == "pular" and av.motivo == "agendado_tisaude"
    assert av.campos_lead["elegivel"] is False and av.campos_lead["id_paciente_tisaude"] == 12
    ts.listar_por_celular.side_effect = RuntimeError("timeout")
    assert _avaliar(MZ(), agendados={12}, ts=ts).motivo == "tisaude_indisponivel"       # não aborda sem conferir; tenta na próxima passada
    ts2 = MagicMock(); ts2.listar_por_celular.return_value = [{"id": 5}]
    assert _avaliar(MZ(), agendados={12}, ts=ts2).acao == "template"                    # paciente sem consulta marcada: segue


def test_atendimento_fechado_ou_janela_fechada_entra_por_template():
    fechado = MZ({"id": 10, "closed_at": "2026-12-07T10:00:00.000Z"}, [_msg(1, AGORA - timedelta(hours=2), "oi")])
    av = _avaliar(fechado)
    assert av.acao == "template" and av.triagem["assumir"] is True and av.campos_lead["triagem"]["resumo"]
    janela_fechada = MZ({"id": 10, "closed_at": None}, [_msg(1, AGORA - timedelta(hours=30), "oi")])
    assert _avaliar(janela_fechada).acao == "template"
    assert _avaliar(MZ()).acao == "template"                                             # sem atendimento localizado
    sem_protocolo = passagem.avaliar({"celular": "5511999990001"}, AGORA, mz=MagicMock(), ts=MagicMock(), agendados=None, cliente=_cliente(SIM))
    assert sem_protocolo.acao == "template" and sem_protocolo.triagem["motivo"] == "sem_conversa"


def test_atendimento_aberto_com_janela_aberta_continua_pelo_contexto_sem_template(monkeypatch):
    monkeypatch.setitem(config.parametros()["disparos"]["passagem"], "protecao_equipe_horas", 1)   # a equipe escreveu há 3 h
    mz = MZ({"id": 10, "closed_at": None, "sector_id": 32139}, [_msg(1, AGORA - timedelta(hours=4), "quanto custa?"),
                                                                 _msg(2, AGORA - timedelta(hours=3), "R$ 800", operador=True, user=7)])
    assert _avaliar(mz).acao == "contexto"
    monkeypatch.setitem(config.parametros()["disparos"]["passagem"], "continuar_pelo_contexto", False)
    assert _avaliar(mz).acao == "template"


def test_conversa_ao_vivo_nao_e_cortada_e_nem_gasta_triagem():
    mz = MZ({"id": 10, "closed_at": None}, [_msg(1, AGORA - timedelta(minutes=40), "quanto custa?"),
                                            _msg(2, AGORA - timedelta(minutes=10), "R$ 800", operador=True, user=7)])
    c = _cliente(SIM)
    av = _avaliar(mz, cliente=c)
    assert av.acao == "pular" and av.motivo == "ao_vivo" and not av.campos_lead
    c.messages.create.assert_not_called()


def test_triagem_que_nao_recomenda_ou_que_falhou_nao_aborda():
    mz = MZ({"id": 10, "closed_at": None}, [_msg(1, AGORA - timedelta(hours=4), "sou paciente, preciso da receita")])
    av = _avaliar(mz, cliente=_cliente('{"assumir": false, "motivo": "ja_paciente", "resumo": "Paciente pede receita.", "pendencia": "", "nome_atendente": null}'))
    assert av.acao == "pular" and av.motivo == "triagem_nao_assumir" and av.campos_lead["triagem"]["motivo"] == "ja_paciente"
    assert _avaliar(mz, cliente=_cliente("???")).motivo == "triagem_pendente"
    # triagem já guardada e sem mensagem nova: não chama o modelo de novo
    guardada = dict(LEAD, triagem={"assumir": False, "motivo": "recusou", "ultima_msg_em": AGORA - timedelta(hours=4)})
    c = _cliente(SIM)
    av2 = _avaliar(mz, cliente=c, lead=guardada)
    assert av2.motivo == "triagem_nao_assumir" and not av2.campos_lead
    c.messages.create.assert_not_called()


# ----------------------------------------------------------------- gravação na conversa da Celeste
class Doc:
    def __init__(self, store, col, id_): self.s, self.col, self.id = store, col, id_
    def get(self): return self
    def to_dict(self): return dict(self.s.setdefault(self.col, {}).get(self.id) or {})
    def set(self, d, merge=False): self.s.setdefault(self.col, {}).setdefault(self.id, {}).update(d)
    def collection(self, nome): return Col(self.s, f"{self.col}/{self.id}/{nome}")


class Col:
    def __init__(self, store, col, filtros=None): self.s, self.col, self.f = store, col, filtros or []
    def document(self, id_=None): return Doc(self.s, self.col, id_ or f"novo{len(self.s.setdefault(self.col, {})) + 1}")
    def where(self, campo, op, valor): return Col(self.s, self.col, self.f + [(campo, valor)])
    def order_by(self, *a, **k): return self
    def stream(self):
        return [Doc(self.s, self.col, i) for i, d in list(self.s.setdefault(self.col, {}).items()) if all(d.get(c) == v for c, v in self.f)]


class DB:
    def __init__(self): self.store = {}
    def collection(self, nome): return Col(self.store, nome)


class CanalQueTraz:
    def __init__(self, fica=True): self.fica, self.atendimento, self.trouxe = fica, None, 0
    def trazer_para_celeste(self): self.trouxe += 1; return self.fica
    def campos_conversa(self): return {"canal": "mktzap", "mktzap_history_id": self.atendimento["id"], "mktzap_setor_id": 40523}


def _av_contexto():
    ms = passagem.normalizar([_msg(1, AGORA - timedelta(hours=4), "quanto custa?"), _msg(2, AGORA - timedelta(hours=3), "R$ 800", operador=True, user=7),
                              _msg(3, AGORA - timedelta(hours=3), "Bem-vindo", operador=True, auto=True)])
    tri = {"assumir": True, "resumo": "Perguntou o valor.", "pendencia": "Vez do lead.", "nome_atendente": "Bia"}
    return passagem.Avaliacao("contexto", "", passagem.Estado({"id": 10, "protocol": "1-10", "closed_at": None, "sector_id": 32139}, ms), tri)


def test_assumir_pelo_contexto_traz_o_atendimento_e_cria_a_conversa_com_o_historico():
    db, cz = DB(), CanalQueTraz()
    cid = passagem.assumir_por_contexto(db, cz, "5511999990001", dict(LEAD, passo=0), _av_contexto(), AGORA)
    conv = db.store["conversas"][cid]
    assert cz.trouxe == 1 and conv["canal"] == "mktzap" and conv["assumida_da_recepcao"] is True and conv["origem"] == "passagem"
    assert conv["status"] == "Em conversa" and conv["aberta"] and conv["resumo_recepcao"] == "Perguntou o valor." and conv["atendente_anterior"] == "Bia"
    assert conv["janela_24h_ate"] == AGORA - timedelta(hours=4) + timedelta(hours=24) and "ultima_msg_celeste_em" not in conv
    msgs = db.store[f"conversas/{cid}/mensagens"]
    assert msgs["mz-1"]["direcao"] == "lead" and msgs["mz-2"]["direcao"] == "humano" and msgs["mz-2"]["autor"] == "recepção"
    assert msgs["mz-3"]["autor"] == "automática" and all(m["importada"] for m in msgs.values())
    lead = db.store["leads"]["5511999990001"]
    assert lead["status_ia"] == "Em conversa" and lead["passo"] == 1 and lead["conversa_id"] == cid and lead["canal_esteira"] == "mktzap"
    with pytest.raises(RuntimeError):
        passagem.assumir_por_contexto(DB(), CanalQueTraz(fica=False), "5511999990001", LEAD, _av_contexto(), AGORA)


def test_template_leva_a_conversa_da_recepcao_como_historico_sem_marcar_resposta():
    db = DB()
    db.collection("conversas").document("c1").set({"status": "Template enviado (1°)"})
    passagem.anexar_ao_template(db, "c1", _av_contexto())
    conv = db.store["conversas"]["c1"]
    assert conv["conversa_recepcao_importada"] == 3 and conv["resumo_recepcao"] == "Perguntou o valor." and conv["status"] == "Template enviado (1°)"
    assert "ultima_msg_lead_em" not in conv and "primeira_msg_lead_em" not in conv and "assumida_da_recepcao" not in conv
    assert len(db.store["conversas/c1/mensagens"]) == 3
    passagem.anexar_ao_template(db, None, _av_contexto())                               # sem conversa: não faz nada


def test_pedir_continuacao_chama_o_orquestrador_com_a_marca_continuar():
    http = MagicMock(); http.post.return_value.json.return_value = {"ok": True, "enviado": 1}
    assert passagem.pedir_continuacao("https://orq", "c1", "tok", http=http) == {"ok": True, "enviado": 1}
    args, kw = http.post.call_args
    assert args[0] == "https://orq/responder" and kw["json"]["conversa_id"] == "c1" and kw["json"]["continuar"] is True and kw["json"]["versao"]
    assert kw["headers"] == {"Authorization": "Bearer tok"}


# ----------------------------------------------------------------- orquestrador, prompt e gateway
def test_contexto_do_lead_assumido_nao_manda_se_apresentar():
    from celeste.orquestrador import prompt
    ctx = prompt.contexto_lead({"nome": "Ana", "contato": "5511999990001", "origem": "passagem", "assumida_da_recepcao": True,
                                "resumo_recepcao": "Perguntou o valor.", "pendencia_recepcao": "Vez do lead.", "atendente_anterior": "Bia"})
    assert "ATENDIMENTO ASSUMIDO DA RECEPÇÃO" in ctx and "NÃO se apresente" in ctx and "quem está atendendo agora é a" in ctx
    assert "Resumo da conversa com a recepção: Perguntou o valor." in ctx and "ficou em aberto por último: Vez do lead." in ctx and "Bia" in ctx
    por_template = prompt.contexto_lead({"nome": "Ana", "contato": "5511999990001", "origem": "disparo", "template_origem": "T1",
                                         "resumo_recepcao": "Perguntou o valor.", "conversa_recepcao_importada": 3})
    assert "JÁ CONVERSOU com a recepção" in por_template and "ASSUMIDO" not in por_template
    sem = prompt.contexto_lead({"nome": "Ana", "contato": "5511999990001", "origem": "disparo"})
    assert "JÁ CONVERSOU com a recepção" not in sem and "ASSUMIDO DA RECEPÇÃO" not in sem   # 10/12: o cadastro simplificado cita a recepção


def test_historico_marca_mensagens_da_equipe_e_automaticas_importadas(monkeypatch):
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as orq
    t0 = AGORA - timedelta(hours=4)
    docs = [("mz-1", {"direcao": "humano", "autor": "automática", "tipo": "text", "texto": "Bem-vindo", "importada": True, "recebido_em": t0}),
            ("mz-2", {"direcao": "lead", "tipo": "text", "texto": "quanto custa?", "importada": True, "recebido_em": t0 + timedelta(minutes=1)}),
            ("mz-3", {"direcao": "humano", "autor": "recepção", "tipo": "text", "texto": "R$ 800", "importada": True, "recebido_em": t0 + timedelta(minutes=2)})]
    col = MagicMock(); col.order_by.return_value.stream.return_value = [SimpleNamespace(id=i, to_dict=lambda d=d: d) for i, d in docs]
    ref = MagicMock(); ref.collection.return_value = col
    turnos, ultimo = orq._historico(ref, MagicMock())
    assert [t["role"] for t in turnos] == ["user", "assistant", "user", "assistant"] and ultimo == "mz-2"
    assert "antes de você assumir" in turnos[0]["content"] and turnos[1]["content"].startswith("[mensagem automática")
    assert turnos[3]["content"].startswith("[mensagem enviada por uma pessoa da equipe")
    assert "NÃO é mensagem do lead" in orq.CONTINUAR_INSTRUCAO and "sem se apresentar" in orq.CONTINUAR_INSTRUCAO
    assert orq.Pedido(conversa_id="c", versao="v").continuar is False


# ----------------------------------------------------------------- a rodada inteira (dublês)
class MZRodada:
    """MarketZap falso: atendimento e mensagens por protocolo."""
    def __init__(self, casos): self.casos = casos
    def atendimentos(self, protocolo=None, **k): return [self.casos[protocolo][0]] if protocolo in self.casos else []
    def mensagens(self, history_id, desde=None): return next(m for a, m in self.casos.values() if a["id"] == history_id)


class CanalRodada:
    nome = "mktzap"

    def __init__(self, mz): self.mz, self.atendimento, self.templates_enviados, self.trazidos = mz, None, [], []
    def templates(self): return [{"name": n, "status": "APPROVED"} for n in config.parametros()["disparos"]["templates"].values()]
    def enviar_template(self, para, nome, params, imagem_cabecalho=None):
        self.templates_enviados.append((para, nome, tuple(params))); self.atendimento = {"id": 900 + len(self.templates_enviados)}
        return f"mktzap-{len(self.templates_enviados)}"
    def trazer_para_celeste(self): self.trazidos.append(self.atendimento["id"]); return True
    def campos_conversa(self): return {"canal": "mktzap", "mktzap_history_id": self.atendimento["id"], "mktzap_setor_id": 40523}


def test_rodada_no_numero_oficial_template_contexto_ao_vivo_e_trava(monkeypatch):
    monkeypatch.setitem(config.parametros()["disparos"]["passagem"], "protecao_equipe_horas", 1)
    agora = datetime.now(timezone.utc)
    criado = agora - timedelta(days=3)
    def lead(final, **k):
        cel = f"551199999000{final}"
        return cel, dict({"celular": cel, "nome": "Ana Souza", "elegivel": True, "opt_out": False, "status_ia": "Não contatado", "passo": 0,
                          "lead_created_at": criado, "mktzap_protocolo": f"1-{final}", "mktzap_history_id": int(final)}, **k)
    db = DB()
    db.store["leads"] = dict([lead(0), lead(1), lead(2), lead(3), lead(4),
                              lead(5, status_ia="Template enviado (2°)", passo=2, ciclos=1, ultimo_template_em=agora - timedelta(days=2))])
    db.store["config"] = {"atendimento": {"numeros_teste": []}}
    aberto, fechado = {"closed_at": None, "sector_id": 32139, "protocol": "x"}, {"closed_at": "2026-12-01T10:00:00.000Z"}
    mz = MZRodada({
        "1-0": (dict(fechado, id=0), [_msg(1, agora - timedelta(days=3), "quanto custa?"), _msg(2, agora - timedelta(days=3), "R$ 800", operador=True, user=7)]),
        "1-1": (dict(aberto, id=1), [_msg(3, agora - timedelta(hours=5), "quanto custa?"), _msg(4, agora - timedelta(hours=4), "R$ 800", operador=True, user=7)]),
        "1-2": (dict(aberto, id=2), [_msg(5, agora - timedelta(minutes=12), "tem horário amanhã?")]),
        "1-3": (dict(aberto, id=3), [_msg(6, agora - timedelta(days=2), "sou paciente, quero a receita")]),
        "1-5": (dict(fechado, id=5), []),
    })
    cz = CanalRodada(mz)
    monkeypatch.setattr(disparos.canal, "para_envio", lambda nome, conv=None: cz)
    monkeypatch.setattr(disparos.time, "sleep", lambda s: None)
    monkeypatch.setattr(disparos.passagem, "agendados_tisaude", lambda ts, dias=180: {77})
    ts = MagicMock(); ts.listar_por_celular.return_value = []
    monkeypatch.setattr(disparos.tisaude, "TiSaude", lambda: ts)
    def triagem(**kw):
        nao = "receita" in kw["messages"][0]["content"]
        return SimpleNamespace(content=[SimpleNamespace(text='{"assumir": false, "motivo": "ja_paciente", "resumo": "Quer receita.", "pendencia": "", "nome_atendente": null}' if nao else SIM)],
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    cliente = MagicMock(); cliente.messages.create.side_effect = triagem
    monkeypatch.setattr(disparos._ApoioPassagem, "cliente", lambda self: cliente)
    continuadas = []
    monkeypatch.setattr(disparos._ApoioPassagem, "continuar", lambda self, cid: continuadas.append(cid))
    # a trava do teste: só os finais 0, 1, 2, 3 e 5 estão liberados; o final 4 fica de fora
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", [f"551199999000{f}" for f in (0, 1, 2, 3, 5)])
    d = dict(config.parametros()["disparos"], limite_diario=100, limite_por_execucao=50, divisao_por_final={})
    resumo = {"dry_run": False, "enviados": 0, "candidatos": 0, "pulados": 0, "erros": 0, "detalhe": []}
    r = disparos._rodar_travado(db, d, resumo, agora, False, None)

    assert r["erros"] == 0 and r["fora_do_teste_mktzap"] == 1 and r["ao_vivo"] == 1 and r["triagem_nao_assumir"] == 1
    assert r["assumidos_pelo_contexto"] == 1 and r["enviados"] == 3 and r["custo_triagem_usd"] > 0
    # final 0 (atendimento fechado) e final 5 (vinha da esteira do número antigo): template de primeiro contato, com o primeiro nome
    assert sorted(cz.templates_enviados) == [("5511999990000", "celeste_1_atendimento_em_aberto", ("Ana",)),
                                             ("5511999990005", "celeste_1_atendimento_em_aberto", ("Ana",))]
    l0 = db.store["leads"]["5511999990000"]
    assert l0["status_ia"] == "Template enviado (1°)" and l0["passo"] == 1 and l0["canal_esteira"] == "mktzap" and l0["triagem"]["assumir"] is True
    c0 = db.store["conversas"][l0["conversa_id"]]
    assert c0["canal"] == "mktzap" and c0["resumo_recepcao"] and c0["conversa_recepcao_importada"] == 2 and "assumida_da_recepcao" not in c0
    assert db.store["leads"]["5511999990005"]["ciclos"] == 2
    # final 1 (aberto, lead falou há 5 h): sem template; a Celeste assume e continua a conversa
    l1 = db.store["leads"]["5511999990001"]
    c1 = db.store["conversas"][l1["conversa_id"]]
    assert continuadas == [l1["conversa_id"]] and cz.trazidos == [1] and c1["assumida_da_recepcao"] is True and l1["status_ia"] == "Em conversa"
    assert not any(t[0] == "5511999990001" for t in cz.templates_enviados)
    hoje = db.store["disparos_diarios"][datetime.now(SP).strftime("%Y-%m-%d")]
    assert "assumidos_pelo_contexto" in hoje and "enviados" in hoje                         # o assumido também conta no limite do dia
    # final 2 (conversa ao vivo): intocado, fica para a próxima passada; final 3 (paciente): não abordado; final 4: fora do teste
    assert db.store["leads"]["5511999990002"]["passo"] == 0 and "triagem" not in db.store["leads"]["5511999990002"]
    assert db.store["leads"]["5511999990003"]["passo"] == 0 and db.store["leads"]["5511999990003"]["triagem"]["motivo"] == "ja_paciente"
    assert db.store["leads"]["5511999990004"]["passo"] == 0 and "triagem" not in db.store["leads"]["5511999990004"]
    assert cliente.messages.create.call_count == 3                                          # finais 0, 1 e 3 (o 5 não tem conversa; o 2 está ao vivo)


def test_divisao_do_estoque_na_rodada_pula_os_outros_finais(monkeypatch):
    agora = datetime(2026, 12, 8, 14, 10, tzinfo=timezone.utc)                              # 11h10 de 08/12 em São Paulo: finais 0 e 1
    monkeypatch.setattr(disparos, "datetime", type("DT", (datetime,), {"now": classmethod(lambda cls, tz=None: agora.astimezone(tz) if tz else agora)}))
    db = DB()
    def lead(final, criado):
        cel = f"551199999000{final}"
        return cel, {"celular": cel, "nome": "Ana", "elegivel": True, "opt_out": False, "status_ia": "Não contatado", "passo": 0, "lead_created_at": criado}
    db.store["leads"] = dict([lead(1, agora - timedelta(days=5)), lead(2, agora - timedelta(days=5))])
    db.store["config"] = {"atendimento": {"numeros_teste": []}}
    cz = CanalRodada(MZRodada({}))
    monkeypatch.setattr(disparos.canal, "para_envio", lambda nome, conv=None: cz)
    monkeypatch.setattr(disparos.time, "sleep", lambda s: None)
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", [])
    d = dict(config.parametros()["disparos"], limite_diario=100, limite_por_execucao=50, passagem={"ativa": False},
             rodadas=[11, 20], rodada_duracao_horas=2, rodada_duracao_por_inicio={})   # como era em 08/12/2026
    r = disparos._rodar_travado(db, d, {"dry_run": False, "enviados": 0, "candidatos": 0, "pulados": 0, "erros": 0, "detalhe": []}, agora, False, None)
    assert r["finais_da_rodada"] == [0, 1] and r["fora_dos_finais_da_rodada"] == 1 and r["enviados"] == 1
    assert [t[0] for t in cz.templates_enviados] == ["5511999990001"]


def test_ensaio_da_passagem_so_para_o_numero_de_teste_e_sem_gravar_em_leads(monkeypatch):
    monkeypatch.setitem(config.parametros()["disparos"]["passagem"], "protecao_equipe_horas", 0.5)
    from celeste.jobs import mktzap_teste
    agora = datetime.now(timezone.utc)
    db = DB()
    db.store["config"] = {"atendimento": {"numeros_teste": ["5511999405671", "5511988887777"]}}
    monkeypatch.setitem(config.parametros()["mktzap"], "somente_numeros", ["5511999405671"])   # com a trava do teste ligada
    with pytest.raises(ValueError):
        mktzap_teste.passagem_teste("5511900000000", db=db)                                 # não é número de teste
    with pytest.raises(ValueError):
        mktzap_teste.passagem_teste("5511988887777", db=db)                                 # número de teste fora do teste do MarketZap
    at = {"id": 10, "protocol": "1-10", "closed_at": None, "sector_id": 38306, "operator_assigned_id": 7}
    cz = CanalRodada(MZRodada({"1-10": (at, [_msg(1, agora - timedelta(hours=2), "quanto custa?"), _msg(2, agora - timedelta(hours=1), "R$ 800", operador=True, user=7)])}))
    cz.localizar_atendimento = lambda tel: at
    plano = mktzap_teste.passagem_teste("5511999405671", "Ana", db=db, canal_mz=cz)
    assert plano["faria"].startswith("continuar pelo contexto") and plano["por_quem"] == {"lead": 1, "atendente": 1, "automatica": 0}
    assert "conversas" not in db.store and not cz.templates_enviados                        # sem --enviar, nada acontece
    continuadas = []
    feito = mktzap_teste.passagem_teste("5511999405671", "Ana", executar=True, db=db, canal_mz=cz, cliente=_cliente(SIM), continuar=continuadas.append)
    conv = db.store["conversas"][feito["conversa_id"]]
    assert feito["acao"] == "contexto" and continuadas == [feito["conversa_id"]] and conv["teste"] is True and conv["assumida_da_recepcao"] is True
    assert "leads" not in db.store and not cz.templates_enviados                            # ensaio: nada em leads, sem template


# ----------------------------------------------------------------- base só com quem está na regra; prioridade da fila (07/12/2026)
def test_quem_saiu_da_regra_sai_da_base_mesmo_estando_na_esteira(monkeypatch):
    """07/12/2026 (clínica): a base é só de 24 h a 4 meses. Lead que já tinha recebido template e passou dos 4 meses sai da base;
    a única exceção é o retorno combinado com data (promessa feita ao lead)."""
    from types import SimpleNamespace
    linha = lambda cel: {"contato": cel[2:], "data": datetime(2026, 7, 10, 12, 0), "nome": "Fulana", "info_extra": None, "status": None,
                         "data_atualizacao": None, "cpf": None, "data_execucao": None}
    existentes = {
        "5511999990001": {"passo": 2, "elegivel": True, "status_ia": "Template enviado (2°)"},             # passou dos 4 meses: sai
        "5511999990002": {"passo": 1, "elegivel": True, "status_ia": "Vamos retornar na data solicitada"},  # retorno combinado: fica
        "5511999990003": {"passo": 0, "elegivel": True, "status_ia": "Não contatado"},                      # continua na regra
    }
    class BQ:
        def query(self, sql):
            if "vw_leads_perdidos_segmentacao" in sql:
                linhas = [dict(linha("5511999990003"), data=datetime(2026, 11, 20, 9, 0))]
            elif "sistemaweb_perdidos" in sql and "gold.leads" not in sql:
                linhas = []
            else:   # filtros sem a janela: os dois que já estão na esteira
                linhas = [linha("5511999990001"), linha("5511999990002")]
            return SimpleNamespace(result=lambda: linhas)
    docs = [SimpleNamespace(id=k, to_dict=lambda v=v: v) for k, v in existentes.items()]
    db = SimpleNamespace(collection=lambda nome: SimpleNamespace(select=lambda campos: SimpleNamespace(stream=lambda: docs)),
                         batch=lambda: None)
    monkeypatch.setattr(base_leads.bigquery, "Client", lambda project=None: BQ())
    monkeypatch.setattr(base_leads.firestore, "Client", lambda project=None: db)
    monkeypatch.setattr(base_leads, "sql_excluidos_pela_clinica", lambda p: "SELECT contato FROM gold.sistemaweb_perdidos")
    r = base_leads.carregar(dry_run=True)
    assert r["na_janela"] == 1 and r["mantidos_em_esteira"] == 1 and r["elegiveis"] == 2
    assert r["sairam_da_base"] == 1 and r["sairam_fora_da_regra"] == 1


def test_fila_comeca_pelos_mais_antigos_que_a_celeste_nunca_abordou():
    """07/12/2026 (clínica): prioridade = nunca abordados primeiro; os já abordados entram depois (não ficam de fora)."""
    from types import SimpleNamespace
    d = config.parametros()["disparos"]
    assert d["priorizar"] == "mais_antigos" and d["nunca_abordados_primeiro"] is True
    doc = lambda nome, passo: SimpleNamespace(id=nome, to_dict=lambda: {"passo": passo})
    # a consulta já vem do mais antigo para o mais novo
    fila = [doc("ago-abordado", 3), doc("set-novo", 0), doc("set-abordado", 1), doc("out-novo", None), doc("nov-novo", 0)]
    assert [x.id for x in disparos.ordenar_fila(fila, d)] == ["set-novo", "out-novo", "nov-novo", "ago-abordado", "set-abordado"]
    assert [x.id for x in disparos.ordenar_fila(fila, dict(d, nunca_abordados_primeiro=False))] == [x.id for x in fila]


def test_quem_virou_perdido_de_ontem_para_ca_vai_na_frente_do_estoque():
    """08/12/2026 (clínica): os perdidos de ontem (e de hoje) saem já na rodada, antes do estoque e com qualquer final."""
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    d = config.parametros()["disparos"]
    assert d["recem_perdidos_primeiro_dias"] == 1
    agora = datetime(2026, 12, 8, 11, 5, tzinfo=disparos.FUSO)
    criado = lambda dia, hora=9: datetime(2026, dia // 100, dia % 100, hora, tzinfo=disparos.FUSO)
    doc = lambda nome, quando, passo=0: SimpleNamespace(id=nome, to_dict=lambda: {"passo": passo, "lead_created_at": quando})
    fila = [doc("set-abordado", criado(910), 2), doc("set-novo", criado(915)), doc("05dez", criado(1205)),
            doc("06dez", criado(1206)), doc("07dez", criado(1207))]
    assert [x.id for x in disparos.ordenar_fila(fila, d, agora)] == ["06dez", "07dez", "set-novo", "05dez", "set-abordado"]
    assert not disparos.recem_perdido({"lead_created_at": criado(1205, 23)}, agora, d)      # virou perdido em 06/12: é estoque
    assert disparos.recem_perdido({"lead_created_at": criado(1206, 0)}, agora, d)           # virou perdido ontem
    sem = {k: v for k, v in d.items() if k != "recem_perdidos_primeiro_dias"}
    assert not disparos.recem_perdido({"lead_created_at": criado(1207)}, agora, sem)
    assert [x.id for x in disparos.ordenar_fila(fila, sem, agora)] == ["set-novo", "05dez", "06dez", "07dez", "set-abordado"]


def test_busca_do_atendimento_antigo_informa_o_periodo():
    """08/12/2026: por protocolo, o MarketZap só devolve atendimento dos últimos 30 dias; mais antigo exige createdFrom
    (HTTP 400 DateRangeRequired derrubou a passagem de 583 leads do estoque na rodada das 11h20)."""
    criado = datetime(2026, 9, 6, 15, 0, tzinfo=timezone.utc)
    pedidos = []
    class MZ:
        def atendimentos(self, protocolo=None, criados_desde=None, **k):
            pedidos.append((protocolo, criados_desde)); return []
    passagem.ler_estado(MZ(), {"mktzap_protocolo": "4017-1", "mktzap_history_id": 1, "lead_created_at": criado})
    assert pedidos == [("4017-1", criado - timedelta(days=2))]
    from celeste.ferramentas.mktzap import MktZap, iso
    mz = MktZap.__new__(MktZap); mz.empresa = 4017; vistos = []
    mz._req = lambda metodo, caminho, **kw: vistos.append(kw["params"]) or []
    mz.atendimentos(protocolo="4017-1", criados_desde=criado)
    assert vistos == [{"createdFrom": iso(criado), "protocol": "4017-1"}]


def test_teto_acumulado_por_rodada_divide_o_dia_entre_11h_e_20h():
    """08/12/2026 (clínica): metade do estoque hoje, metade dela às 11h e a outra às 20h."""
    d = dict(config.parametros()["disparos"], limite_diario=822, rodadas=[11, 20], rodada_duracao_horas=2,
             limite_acumulado_por_rodada={"2026-12-08": {"11": 411, "20": 822}})
    em = lambda dia, h: datetime(2026, 12, dia, h, 30, tzinfo=disparos.FUSO)
    assert disparos.limite_do_dia(d, em(8, 11)) == 411 and disparos.limite_do_dia(d, em(8, 12)) == 411
    assert disparos.limite_do_dia(d, em(8, 20)) == 822
    assert disparos.limite_do_dia(d, em(9, 11)) == 822                                      # outro dia: só o limite diário
    assert disparos.limite_do_dia(dict(d, limite_diario=300), em(8, 20)) == 300             # o limite diário continua mandando
    assert disparos.limite_do_dia({k: v for k, v in d.items() if k != "limite_acumulado_por_rodada"}, em(8, 11)) == 822


# ----------------------------------------------------------------- 08/12/2026: caixa dos Médicos e equipe recente
def test_atendimento_na_caixa_dos_medicos_ou_da_gerencia_nunca_e_assumido():
    """Caso real: a Celeste tirou da caixa dos Médicos uma lead que a Dra. Erica atendia 3 h antes."""
    msgs = [_msg(1, AGORA - timedelta(days=3), "quanto custa?"), _msg(2, AGORA - timedelta(days=3), "R$ 800", operador=True, user=7)]
    for setor in (34184, 32140):
        c = _cliente(SIM)
        av = _avaliar(MZ({"id": 10, "closed_at": None, "sector_id": setor}, msgs), cliente=c)
        assert av.acao == "pular" and av.motivo == "setor_protegido" and not av.campos_lead
        c.messages.create.assert_not_called()                                  # nem gasta a triagem
    assert _avaliar(MZ({"id": 10, "closed_at": None, "sector_id": 32139}, msgs)).acao != "pular"   # recepção, parada há 3 dias: assume


def test_equipe_que_escreveu_nas_ultimas_24h_nao_perde_o_atendimento():
    caso_ana = [_msg(1, AGORA - timedelta(hours=4), "Esse exame já faz parte da consulta?"),
                _msg(2, AGORA - timedelta(hours=3, minutes=20), "A tricoscopia já está sim!!", operador=True, user=7)]
    av = _avaliar(MZ({"id": 10, "closed_at": None, "sector_id": 32139}, caso_ana))
    assert av.acao == "pular" and av.motivo == "equipe_recente"
    ontem = [_msg(1, AGORA - timedelta(hours=26), "quanto custa?"), _msg(2, AGORA - timedelta(hours=25), "R$ 800", operador=True, user=7)]
    assert _avaliar(MZ({"id": 10, "closed_at": None, "sector_id": 32139}, ontem)).acao == "template"   # 25 h: assume (janela fechada)
    so_o_lead = [_msg(1, AGORA - timedelta(hours=2), "quanto custa?")]                                  # recepção nem respondeu
    assert _avaliar(MZ({"id": 10, "closed_at": None, "sector_id": 32139}, so_o_lead)).acao == "contexto"


def test_canal_nunca_move_atendimento_da_caixa_dos_medicos():
    from celeste.ferramentas.canal import CanalMktZap
    from celeste.ferramentas.mktzap import MktZapErro
    mz = MagicMock()
    cz = CanalMktZap({"contato": "5511999990000"}, mz=mz)
    cz.atendimento = {"protocol": "1-10", "sector_id": 34184, "operator_assigned_id": 5}
    with pytest.raises(MktZapErro):
        cz.trazer_para_celeste()
    mz.mudar_setor.assert_not_called() and mz.tirar_do_automatico.assert_not_called()
    assert cz.atendimento["sector_id"] == 34184 and cz.atendimento["operator_assigned_id"] == 5


def test_numero_da_equipe_nunca_e_abordado_nem_puxado():
    """09/12/2026 (clínica, incidente Tati): número em mktzap.nunca_atender fica fora de tudo no número oficial."""
    from datetime import datetime, timezone
    from celeste.ferramentas import canal
    from celeste.jobs import passagem
    assert canal.nunca_atender("5511980567117") and canal.nunca_atender("11980567117")
    assert not canal.nunca_atender("5511999405671")
    av = passagem.avaliar({"celular": "5511980567117"}, datetime.now(timezone.utc), mz=None, ts=None, agendados=None, cliente=None)
    assert av.acao == "pular" and av.motivo == "nunca_atender"


def test_mensagem_com_o_usuario_da_celeste_nao_conta_como_atendente():
    """09/12/2026: a Celeste é Responsável no MarketZap; o que sai com o usuário dela não é a equipe escrevendo."""
    from celeste.ferramentas.canal import usuario_celeste
    msgs = [{"id": 1, "created_at": "2026-12-09T10:00:00.000Z", "message": "Oi", "sent_by_operator": 1, "sent_by_auto": 0,
             "user_id": usuario_celeste()},
            {"id": 2, "created_at": "2026-12-09T10:01:00.000Z", "message": "Oi, aqui é a recepção", "sent_by_operator": 1,
             "sent_by_auto": 0, "user_id": 555}]
    quem = [m["quem"] for m in passagem.normalizar(msgs)]
    assert quem == ["automatica", "atendente"]
