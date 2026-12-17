# -*- coding: utf-8 -*-
"""Testes do orquestrador sem rede: prompt em camadas, separação de balões, ciclo de ferramentas com Claude simulado."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import json
import pytest

from celeste.comum import config
from celeste.orquestrador import ferramentas_ia, motor, prompt


# ------------------------------------------------------------------ prompt
def test_camadas_estaveis_renderiza_sem_placeholders_criticos():
    s = prompt.camadas_estaveis("leads_perdidos")
    assert "Celeste" in s
    assert "5511916069009" not in s  # a Celeste nunca escreve o número da recepção (vai por botão)
    assert "{{ia.nome_atendente}}" not in s
    assert "PARÂMETROS DA CLÍNICA" in s and "INSTRUÇÃO DA FRENTE" in s


def test_renderizar_lista_vira_yaml():
    out = prompt.renderizar("x {{ia.encaminhar_recepcao_quando}} y {{nao.existe}}", config.parametros())
    assert "lead já é paciente" in out and "{{nao.existe}}" in out


def test_contexto_lead_so_campos_presentes():
    c = prompt.contexto_lead({"nome": "Ana", "contato": "5511", "frente": "leads_perdidos"})
    assert "Nome: Ana" in c and "Objeção" not in c


# ------------------------------------------------------------------ balões
@pytest.mark.parametrize("texto,esperado", [
    ("Oi!\n---\nTudo bem?", ["Oi!", "Tudo bem?"]),
    ("---\nSó um", ["Só um"]),
    ("Sem separador", ["Sem separador"]),
    ("", []),
])
def test_separar_baloes(texto, esperado):
    assert motor.separar_baloes(texto) == esperado


def test_delay_humano_dentro_dos_limites():
    for _ in range(200):
        assert 2 <= motor.delay_humano() <= 9
        assert 2 <= motor.delay_humano(fora_horario=True) <= 9


# ------------------------------------------------------------------ ferramentas
def _ctx(conv=None, ts=None):
    return ferramentas_ia.Contexto(conversa=conv or {"id": "c1", "frente": "leads_perdidos"}, telefone="5511999990000", tisaude=ts or MagicMock(),
                                   viacep=lambda cep: {"endereco": "R", "bairro": "B", "cidade": "C", "uf": "SP"} if cep == "01001000" else {},
                                   enviar_video=lambda v: "wamid-v", avisar_recepcao=MagicMock(),
                                   atualizar=lambda campos: None)


def test_agendar_recusa_horario_nao_oferecido():
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 1, "profissional": "dr_lucas", "data": "2026-10-13", "hora": "10:00"}, _ctx())
    assert erro and "buscar_horarios" in saida


def test_buscar_horarios_e_agendar_ok():
    ts = MagicMock()
    ts.buscar_horarios.return_value = [{"data": "2026-10-13", "hora": "10:00"}]
    ts.agendar_consulta.return_value = {"id": 42, "status": 0}
    conv = {"id": "c1", "frente": "leads_perdidos"}
    ctx = _ctx(conv, ts)
    ctx.atualizar = lambda campos: conv.update(campos)
    ferramentas_ia.executar("buscar_horarios", {"profissional": "dr_lucas", "a_partir_de": "", "dias": 14}, ctx)
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 1, "profissional": "dr_lucas", "data": "2026-10-13", "hora": "10:00"}, ctx)
    assert not erro and '"id_agendamento": 42' in saida and conv["status"] == "Agendado"
    assert "Celeste" in ts.agendar_consulta.call_args.kwargs["observacoes"]


def test_buscar_horarios_dia_cheio_ja_devolve_os_proximos_livres():
    """10/12/2026 (caso Tayna): dia 15 sem vaga → a busca segue até 60 dias; a Celeste não sugere dias que não consultou."""
    import json
    ts = MagicMock()
    ts.buscar_horarios.side_effect = lambda p, dias, a_partir_de: [] if dias == 1 else [{"data": "2027-01-12", "hora": "13:00"}, {"data": "2027-01-12", "hora": "14:00"}]
    conv = {"id": "c1", "frente": "leads_perdidos"}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dr_lucas", "a_partir_de": "2026-12-15", "dias": 1, "dia_semana": "", "hora": ""}, ctx)
    r = json.loads(saida)
    assert not erro and r["sem_vaga_no_periodo_pedido"] and [l["data"] for l in r["livres"]] == ["2027-01-12", "2027-01-12"]
    assert "NÃO há vaga 15/12" in r["aviso"] and "nunca sugira outro dia" in r["aviso"]
    assert [c.kwargs["dias"] for c in ts.buscar_horarios.call_args_list] == [1, 60]
    # com vaga no dia pedido: uma busca só, sem aviso de período vazio
    ts.buscar_horarios.side_effect = None; ts.buscar_horarios.reset_mock(); ts.buscar_horarios.return_value = [{"data": "2026-12-15", "hora": "13:00"}]
    r = json.loads(ferramentas_ia.executar("buscar_horarios", {"profissional": "dr_lucas", "a_partir_de": "2026-12-15", "dias": 1, "dia_semana": "", "hora": ""}, ctx)[0])
    assert not r["sem_vaga_no_periodo_pedido"] and ts.buscar_horarios.call_count == 1


def test_criar_paciente_exige_responsavel_para_menor():
    e = {"nome": "Joana Silva", "cpf": "1", "nascimento": "01/01/2015", "sexo": "Feminino", "email": "a@b", "como_conheceu": "GOOGLE",
         "cep": "01001000", "numero": "1", "complemento": "", "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": ""}
    saida, erro = ferramentas_ia.executar("criar_paciente", e, _ctx())
    assert erro and "responsável" in saida


def test_criar_paciente_cep_invalido():
    e = {"nome": "Joana Silva", "cpf": "1", "nascimento": "01/01/1990", "sexo": "Feminino", "email": "a@b", "como_conheceu": "GOOGLE",
         "cep": "00000", "numero": "1", "complemento": "", "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": ""}
    saida, erro = ferramentas_ia.executar("criar_paciente", e, _ctx())
    assert erro and "CEP" in saida


def test_video_nao_repete():
    conv = {"id": "c1"}
    ctx = _ctx(conv)
    ctx.atualizar = lambda campos: conv.update(campos)
    s1, _ = ferramentas_ia.executar("enviar_video", {"video": "institucional", "reenviar": False}, ctx)
    s2, _ = ferramentas_ia.executar("enviar_video", {"video": "institucional", "reenviar": False}, ctx)
    s3, _ = ferramentas_ia.executar("enviar_video", {"video": "institucional", "reenviar": True}, ctx)
    assert '"ok": true' in s1 and "já enviado" in s2 and '"ok": true' in s3


def test_encaminhar_encerra_e_avisa():
    ctx = _ctx()
    ferramentas_ia.executar("encaminhar_recepcao", {"motivo": "assunto_clinico", "resumo": "quer receita"}, ctx)
    assert ctx.encerrar and ctx.avisar_recepcao.called


def test_paciente_em_tratamento_so_encaminha_com_cadastro_confirmado():
    """04/12/2026 (clínica): 'tenho tratamento aí' não basta; a Celeste confirma no TI Saúde antes de passar para a recepção."""
    ctx = _ctx({"id": "c1", "frente": "leads_perdidos", "paciente_tisaude_ausente": True})
    pedido = {"motivo": "paciente_em_tratamento", "resumo": "diz que trata na clínica", "cpf_pedido_e_nao_informado": False}
    saida, erro = ferramentas_ia.executar("encaminhar_recepcao", pedido, ctx)
    assert erro and "CPF" in saida and not ctx.encerrar and not ctx.avisar_recepcao.called
    # CPF sem cadastro: não é paciente, não vai para a recepção; a Celeste agenda
    ctx.ts.buscar_paciente.return_value = None
    s2, _ = ferramentas_ia.executar("buscar_paciente", {"cpf": "111.444.777-35", "nome_completo": ""}, ctx)
    assert "NÃO é paciente" in s2 and ctx.conversa["cpf_sem_cadastro"] is True
    s3, erro3 = ferramentas_ia.executar("encaminhar_recepcao", pedido, ctx)
    assert erro3 and "não é paciente" in s3 and not ctx.encerrar
    # cadastro confirmado (pelo telefone ou pelo CPF): encaminha
    ctx2 = _ctx({"id": "c2", "frente": "leads_perdidos", "id_paciente_tisaude": 123})
    _, erro4 = ferramentas_ia.executar("encaminhar_recepcao", pedido, ctx2)
    assert not erro4 and ctx2.encerrar and ctx2.avisar_recepcao.called
    # lead não informou o CPF depois de pedido: encaminha, com o aviso de cadastro não confirmado no resumo
    ctx3 = _ctx({"id": "c3", "frente": "leads_perdidos", "paciente_tisaude_ausente": True})
    _, erro5 = ferramentas_ia.executar("encaminhar_recepcao", {**pedido, "cpf_pedido_e_nao_informado": True}, ctx3)
    assert not erro5 and ctx3.encerrar and "NÃO confirmado" in ctx3.avisar_recepcao.call_args.args[1]
    # os outros motivos continuam sem exigir confirmação
    ctx4 = _ctx({"id": "c4", "frente": "leads_perdidos", "paciente_tisaude_ausente": True})
    _, erro6 = ferramentas_ia.executar("encaminhar_recepcao", {"motivo": "pediu_pessoa", "resumo": "x", "cpf_pedido_e_nao_informado": False}, ctx4)
    assert not erro6 and ctx4.encerrar


def test_contexto_e_prompt_mandam_confirmar_o_paciente_pelo_cpf():
    assert "só encaminhe à recepção se o cadastro for encontrado" in open(prompt.__file__, encoding="utf-8").read()
    assert "confirme antes de encaminhar" in prompt.camadas_estaveis("leads_perdidos")


def test_prompt_trata_reclamacao_de_excesso_de_mensagens_como_opt_out():
    """04/12/2026 (clínica): 'como vocês são chatos' = desculpa em um balão + registrar_opt_out, sem 'se preferir, deixo de enviar'."""
    p = prompt.camadas_estaveis("leads_perdidos")
    assert "Reclamação do excesso de mensagens é pedido de saída" in p and "chame `registrar_opt_out` na mesma resposta" in p


def test_schemas_estritos():
    for f in ferramentas_ia.FERRAMENTAS:
        assert f.get("strict") is True or f["name"] in SEM_STRICT   # 08/12/2026: limite de gramática da API (ver teste abaixo)
        assert f["input_schema"]["additionalProperties"] is False
        assert set(f["input_schema"]["required"]) == set(f["input_schema"]["properties"])


# ------------------------------------------------------------------ motor com Claude simulado
def _uso(**k):
    base = {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    base.update(k)
    return SimpleNamespace(**base)


def _resp(stop, content, modelo="claude-opus-5-5", uso=None):
    return SimpleNamespace(stop_reason=stop, content=content, model=modelo, usage=uso or _uso())


def test_motor_ciclo_de_ferramenta_e_custo(monkeypatch):
    monkeypatch.setattr(motor.portao, "ativo", lambda: False)   # custo medido sem o revisor
    cliente = MagicMock()
    tool_use = SimpleNamespace(type="tool_use", id="tu1", name="buscar_horarios", input={"profissional": "dr_lucas", "a_partir_de": "", "dias": 7})
    cliente.beta.messages.create.side_effect = [
        _resp("tool_use", [tool_use]),
        _resp("end_turn", [SimpleNamespace(type="text", text="Tenho terça 10h\n---\nTe serve?")], uso=_uso(cache_read_input_tokens=20000)),
    ]
    ts = MagicMock(); ts.buscar_horarios.return_value = [{"data": "2026-10-13", "hora": "10:00"}]
    m = motor.Motor(cliente=cliente)
    res = m.responder("leads_perdidos", {"id": "c1", "contato": "55", "nome": "Ana"}, [{"role": "user", "content": "oi"}], _ctx(ts=ts))
    assert res.baloes == ["Tenho terça 10h", "Te serve?"]
    assert res.chamadas == 2 and res.ferramentas[0]["nome"] == "buscar_horarios"
    # custo pelo preço do modelo da resposta (opus 5.5 no mock): 2×(1000 in + 100 out) + 20000 de cache lido
    pr = config.parametros()["modelos"]["precos_usd_por_milhao"]["claude-opus-5-5"]
    assert abs(res.custo_usd - (2 * (1000 * pr["entrada"] + 100 * pr["saida"]) / 1e6 + 20000 * pr["cache_leitura"] / 1e6)) < 1e-9
    # contexto do lead foi injetado na 1ª mensagem; system tem cache_control
    kwargs = cliente.beta.messages.create.call_args_list[0].kwargs
    assert kwargs["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert "Nome: Ana" in kwargs["messages"][0]["content"]
    assert kwargs["model"] == config.parametros()["modelos"]["conversa"]


def test_motor_fallback_para_sonnet():
    cliente = MagicMock()
    req = MagicMock()
    cliente.beta.messages.create.side_effect = [
        anthropic.InternalServerError("boom", response=MagicMock(status_code=500, headers={}), body=None),
        _resp("end_turn", [SimpleNamespace(type="text", text="Oi!")], modelo="claude-sonnet-5-5"),
    ]
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", {"id": "c1"}, [{"role": "user", "content": "oi"}], _ctx())
    assert res.modelo == config.parametros()["modelos"]["conversa_fallback"] and res.baloes == ["Oi!"]
    assert cliente.beta.messages.create.call_args_list[1].kwargs["model"] == config.parametros()["modelos"]["conversa_fallback"]


def test_motor_refusal():
    cliente = MagicMock()
    cliente.beta.messages.create.return_value = _resp("refusal", [])
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", {"id": "c1"}, [{"role": "user", "content": "oi"}], _ctx())
    assert res.refusal and res.baloes == []


def test_motor_preserva_texto_antes_da_ferramenta():
    cliente = MagicMock()
    tool_use = SimpleNamespace(type="tool_use", id="tu1", name="registrar_opt_out", input={"motivo": "pediu"})
    cliente.beta.messages.create.side_effect = [
        _resp("tool_use", [SimpleNamespace(type="text", text="Tudo certo, não mando mais."), tool_use]),
        _resp("end_turn", [SimpleNamespace(type="text", text="Obrigada!")]),
    ]
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", {"id": "c1"}, [{"role": "user", "content": "SAIR"}], _ctx())
    assert res.baloes == ["Tudo certo, não mando mais.", "Obrigada!"]


def test_formato_saida_tem_data_atual():
    from datetime import datetime
    s = prompt.formato_saida(datetime(2026, 10, 13, 9, 5))
    assert "terça-feira, 13/10/2026 09:05" in s


def test_status_sem_data_vira_ira_retornar():
    conv = {"id": "c1"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    ferramentas_ia.executar("atualizar_status", {"status": "Vamos retornar na data solicitada", "data_retorno": ""}, ctx)
    assert conv["status"] == "Irá nos retornar"
    ferramentas_ia.executar("atualizar_status", {"status": "Vamos retornar na data solicitada", "data_retorno": "2026-11-03"}, ctx)
    assert conv["status"] == "Vamos retornar na data solicitada" and conv["proximo_recontato_em"] == "2026-11-03"


def test_botao_url_payload():
    from celeste.ferramentas import meta as m
    cliente = m.Meta(session=MagicMock())
    cliente._post = MagicMock(return_value={"messages": [{"id": "wamid.x"}]})
    wamid = cliente.enviar_botao_url("5511", "Toque abaixo", "Falar com Recepção", "https://wa.me/5511916069009")
    corpo = cliente._post.call_args.args[1]
    assert wamid == "wamid.x" and corpo["type"] == "interactive" and corpo["interactive"]["type"] == "cta_url"
    assert corpo["interactive"]["action"]["parameters"] == {"display_text": "Falar com Recepção", "url": "https://wa.me/5511916069009"}


def test_encaminhar_nao_devolve_link():
    ctx = _ctx()
    saida, erro = ferramentas_ia.executar("encaminhar_recepcao", {"motivo": "pediu_pessoa", "resumo": "x"}, ctx)
    assert not erro and "wa.me" not in saida and "Falar com Recepção" in prompt.formato_saida()


def test_modo_teste_gate(monkeypatch):
    import sys
    import google.cloud.firestore as fs
    monkeypatch.setattr(fs, "Client", lambda **k: None)   # o módulo cria um cliente Firestore ao importar
    sys.modules.pop("celeste.orquestrador.app", None)
    from celeste.orquestrador import app as orq
    class Doc:
        def __init__(self, d): self._d = d
        def to_dict(self): return self._d
    class Ref:
        def __init__(self, d, exists=True): self._d, self.exists = d, exists
        def get(self): return self
        def to_dict(self): return self._d
    class DB:
        def __init__(self, cfg, leads, nunca_disparados=()): self.cfg, self.leads, self.nunca_disparados = cfg, leads, set(nunca_disparados)
        def collection(self, nome):
            db = self
            class Col:
                def document(self, id_):
                    if nome == "config": return Ref(db.cfg)
                    return Ref({"passo": 1 if id_ in db.leads else 0}, exists=id_ in db.leads or id_ in db.nunca_disparados)
            return Col()
    monkeypatch.setattr(orq, "db", DB({"modo": "teste", "numeros_teste": ["5511999990000"]}, {"5511555550000"}))
    assert orq._pode_responder("5511999990000") and not orq._pode_responder("5511555550000") and not orq._pode_responder("5511777770000")
    monkeypatch.setattr(orq, "db", DB({"modo": "producao", "numeros_teste": ["5511999990000"]}, {"5511555550000"}, nunca_disparados={"5511666660000"}))
    assert orq._pode_responder("5511555550000") and orq._pode_responder("5511999990000") and not orq._pode_responder("5511777770000")
    assert not orq._pode_responder("5511666660000")   # 25/10/2026: lead da base que ainda não recebeu template não é atendido
    monkeypatch.setattr(orq, "db", DB({"modo": "aberto"}, set()))
    assert orq._pode_responder("5511777770000")


def test_tisaude_simulado_nao_grava():
    from datetime import date
    from celeste.ferramentas.tisaude_simulado import TiSaudeSimulado
    ts = TiSaudeSimulado(session=MagicMock())
    ts._req = MagicMock(side_effect=AssertionError("escrita real não pode acontecer"))
    p = ts.criar_paciente({"nome": "TESTE", "cpf": "1"})
    a = ts.agendar_consulta(id_paciente=p["id"], profissional_id="dr_lucas", data=date(2026, 10, 13), hora="10:00", observacoes="x")
    assert p["simulado"] and a["simulado"] and a["id"] >= 900000 and len(ts.simulados) == 2
    assert "cpf" not in ts.simulados[0]["dados"]


def test_contexto_espontaneo():
    c = prompt.contexto_lead({"nome": "Ana", "contato": "5511", "frente": "leads_perdidos", "origem": "espontaneo"})
    assert "espontâneo" in c and "nenhum template" in c and "Origem: espontaneo" not in c


@pytest.mark.parametrize("entrada,esperado", [
    ("posso te enviar um vídeo — assim você conhece", "posso te enviar um vídeo, assim você conhece"),
    ("não trabalhamos com descontos – os valores são tabelados", "não trabalhamos com descontos, os valores são tabelados"),
    ("*Dra. Luciana – R$ 1.200,00*", "*Dra. Luciana, R$ 1.200,00*"),
    ("- primeiro item\n- segundo item", "- primeiro item\n- segundo item"),
    ("Oi! 😊 Tudo bem?", "Oi! 😊 Tudo bem?"),
])
def test_limpar_pontuacao(entrada, esperado):
    assert motor.limpar_pontuacao(entrada) == esperado


def test_separar_baloes_descarta_so_traco():
    assert motor.separar_baloes("Oi!\n---\n—\n---\nTudo bem?") == ["Oi!", "Tudo bem?"]


def test_motor_modelo_forcado_haiku_sem_thinking():
    cliente = MagicMock()
    cliente.beta.messages.create.return_value = _resp("end_turn", [SimpleNamespace(type="text", text="Oi, ainda por aí?")], modelo="claude-haiku-4-5")
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", {"id": "c1"}, [{"role": "user", "content": "oi"}], _ctx(), modelo="claude-haiku-4-5")
    kwargs = cliente.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-haiku-4-5" and "thinking" not in kwargs and res.modelo == "claude-haiku-4-5"


def test_contexto_paciente_pre_verificado():
    c = prompt.contexto_lead({"nome": "Ana", "contato": "5511", "id_paciente_tisaude": 6436, "paciente_tisaude_nome": "ANA"})
    assert "JÁ É PACIENTE" in c and "6436" in c
    c2 = prompt.contexto_lead({"nome": "Ana", "contato": "5511", "paciente_tisaude_ausente": True})
    assert "NÃO cadastrado" in c2


def test_sinalizar_revisao():
    conv = {"id": "c1"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("sinalizar_revisao", {"duvida": "tem algum preparo?"}, ctx)
    assert not erro and conv["revisar"] and conv["duvidas_pendentes"] == ["tem algum preparo?"]


def test_base_tem_preparo_e_prompt_tem_regra():
    from celeste.comum import config
    kb = (config.RAIZ / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    assert "cabelos limpos e secos" in kb and "Não inventa informação" in pr and "sinalizar_revisao" in pr


def test_contexto_numero_de_outra_pessoa():
    c = prompt.contexto_lead({"nome": "Tati", "contato": "5511", "id_paciente_tisaude": 4942, "paciente_tisaude_nome": "ARTHUR SPERRY CEZAR FILHO"})
    assert "outra pessoa" in c and "Arthur" in c and "confirme" in c
    c2 = prompt.contexto_lead({"nome": "Arthur Cezar", "contato": "5511", "id_paciente_tisaude": 4942, "paciente_tisaude_nome": "ARTHUR SPERRY CEZAR FILHO"})
    assert "JÁ É PACIENTE" in c2


def test_cancelar_exige_motivo_solucao_e_confirmacao():
    ts = MagicMock(); conv = {"id": "c1"}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    base = {"id_agendamento": 1, "motivo_do_lead": "", "solucao_oferecida": "", "lead_confirmou_apos_solucao": False}
    s, erro = ferramentas_ia.executar("cancelar", dict(base), ctx); assert erro and "solução" in s and not ts.cancelar.called   # 26/10: motivo opcional
    s, erro = ferramentas_ia.executar("cancelar", dict(base, motivo_do_lead="vai viajar"), ctx); assert erro and "solução" in s
    s, erro = ferramentas_ia.executar("cancelar", dict(base, motivo_do_lead="vai viajar", solucao_oferecida="remarcar sexta 10h"), ctx); assert erro and "confirmou" in s
    s, erro = ferramentas_ia.executar("cancelar", dict(base, motivo_do_lead="vai viajar", solucao_oferecida="remarcar sexta 10h", lead_confirmou_apos_solucao=True), ctx)
    assert not erro and ts.cancelar.called and conv["motivo_cancelamento"] == "vai viajar"


# ------------------------------------------------------------------ identificação do paciente (CPF manda)
def _ts_fake(por_celular, por_cpf):
    from celeste.ferramentas import tisaude
    ts = tisaude.TiSaude.__new__(tisaude.TiSaude)
    def req(metodo, caminho, *, params=None, **kw):
        if "celular" in (params or {}):
            return {"data": por_celular}
        return {"data": [p for p in por_cpf if params.get("busca") in (p["cpf"], p["nome"])]}
    ts._req = req
    return ts


def test_buscar_paciente_cpf_decide_mesmo_com_telefone_de_outra_pessoa():
    pai = {"id": 4942, "nome": "ARTHUR SPERRY CEZAR FILHO", "cpf": "11111111111"}
    tati = {"id": 2301, "nome": "TATIANA FREITAS", "cpf": "22222222222"}
    ts = _ts_fake([pai, tati], [pai, tati])
    assert ts.buscar_paciente(celular="5511980567117", cpf="222.222.222-22")["id"] == 2301
    assert ts.buscar_paciente(celular="5511980567117") is None                      # ambíguo sem nome
    assert ts.buscar_paciente(celular="5511980567117", nome="Tatiana Freitas")["id"] == 2301   # desempate pelo nome
    assert ts.buscar_paciente(cpf="33333333333") is None                            # CPF não cadastrado não cai para o telefone
    assert len(ts.listar_por_celular("5511980567117")) == 2


def test_ferramenta_buscar_paciente_por_cpf_confirma_identidade():
    ts = MagicMock(); ts.buscar_paciente.return_value = {"id": 2301, "nome": "TATIANA FREITAS"}
    conv = {"id": "c1", "id_paciente_tisaude": 4942, "paciente_tisaude_nome": "ARTHUR SPERRY CEZAR FILHO"}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("buscar_paciente", {"cpf": "698.005.450-34", "nome_completo": ""}, ctx)
    assert not erro and '"id": 2301' in saida
    assert ts.buscar_paciente.call_args.kwargs == {"cpf": "69800545034"}            # só CPF, nunca o telefone junto
    assert conv["id_paciente_tisaude"] == 2301 and conv["identidade_confirmada"] and conv["paciente_tisaude_nome"] == "TATIANA FREITAS"
    ts.buscar_paciente.return_value = None
    saida, erro = ferramentas_ia.executar("buscar_paciente", {"cpf": "69800545034", "nome_completo": ""}, ctx)
    assert not erro and '"encontrado": false' in saida and "criar_paciente" in saida
    saida, erro = ferramentas_ia.executar("buscar_paciente", {"cpf": "123", "nome_completo": ""}, ctx)
    assert erro and "11 dígitos" in saida


def test_consulta_da_amiga_pede_celular_e_conta_como_segunda_consulta():
    # 12/12/2026 (clínica): cadastro = nome completo, celular e CPF. A lead marcou a dela e pediu para marcar para a amiga:
    # o cadastro da amiga exige o celular DELA e a consulta dela entra em agendamentos_adicionais (2 consultas da Celeste).
    ts = MagicMock(); ts.buscar_paciente.return_value = None; ts.criar_paciente.return_value = {"id": 900}
    ts.buscar_horarios.return_value = [{"data": "2027-01-14", "hora": "17:00"}]
    ts.agendar_consulta.return_value = {"id": 555, "status": 0}
    ts.agenda.return_value = []
    ts.detalhe_agendamento.return_value = {"idPcte": 800, "data": "2027-01-14", "hora": "16:00:00", "status": 0}
    conv = {"id": "c1", "frente": "leads_perdidos", "contato": "5562985650000", "nome": "Lucia Mundim", "id_paciente_tisaude": 800,
            "paciente_tisaude_nome": "LUCIA MUNDIM", "id_agendamento_tisaude": 444, "status": "Agendado",
            "agendamento": {"data": "2027-01-14", "hora": "16:00", "profissional": "dra_luciana"}}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    amiga = {"nome": "Marcia Carneiro de Souza Silveira", "cpf": "39053344705", "celular": "", "passaporte": "", "nascimento": "", "sexo": "Feminino",
             "email": "", "como_conheceu": "", "cep": "", "numero": "", "complemento": "", "responsavel": "", "parentesco_responsavel": "",
             "cpf_responsavel": "", "dados_genericos": False}
    saida, erro = ferramentas_ia.executar("criar_paciente", amiga, ctx)
    assert erro and "celular DELA" in saida and not ts.criar_paciente.called
    saida, erro = ferramentas_ia.executar("criar_paciente", {**amiga, "celular": "(62) 98111-2222"}, ctx)
    assert not erro and '"id": 900' in saida
    assert ts.criar_paciente.call_args.args[0]["celular"] == "62981112222"            # o celular dela, não o do WhatsApp da lead
    assert conv["id_paciente_tisaude"] == 800 and conv["pacientes_adicionais"] == [{"id": 900, "nome": "Marcia Carneiro de Souza Silveira"}]
    ferramentas_ia.executar("buscar_horarios", {"profissional": "dra_luciana", "a_partir_de": "2027-01-14", "dias": 1}, ctx)
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 900, "profissional": "dra_luciana", "data": "2027-01-14", "hora": "17:00"}, ctx)
    assert not erro and '"id_agendamento": 555' in saida and "Marcia" in saida
    assert conv["id_agendamento_tisaude"] == 444 and conv["agendamento"]["hora"] == "16:00"   # a consulta de quem fala não muda
    ad = conv["agendamentos_adicionais"]
    assert len(ad) == 1 and ad[0]["id"] == 555 and ad[0]["id_paciente"] == 900 and ad[0]["data"] == "2027-01-14" and ad[0]["agendado_em"]
    c = prompt.contexto_lead(conv)
    assert "CONSULTA DE OUTRA PESSOA" in c and "Marcia" in c and "celular com DDD e o CPF dela" in c
    # sem celular próprio: 'mesmo' = o número da conversa
    ts.criar_paciente.return_value = {"id": 901}
    saida, erro = ferramentas_ia.executar("criar_paciente", {**amiga, "nome": "Joana Pereira Lima", "cpf": "69800545034", "celular": "mesmo"}, ctx)
    assert not erro and ts.criar_paciente.call_args.args[0]["celular"] == "5511999990000"
    # cancelar só a da amiga: a da lead continua
    saida, erro = ferramentas_ia.executar("cancelar", {"id_agendamento": 555, "motivo_do_lead": "x", "solucao_oferecida": "remarcar", "lead_confirmou_apos_solucao": True}, ctx)
    assert not erro and conv["agendamentos_adicionais"] == [] and conv["id_agendamento_tisaude"] == 444 and conv["status"] == "Agendado"


def test_criar_paciente_nao_reaproveita_id_de_outra_pessoa():
    ts = MagicMock(); ts.buscar_paciente.return_value = None; ts.criar_paciente.return_value = {"id": 777}
    conv = {"id": "c1", "id_paciente_tisaude": 4942, "paciente_tisaude_nome": "ARTHUR SPERRY CEZAR FILHO"}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    e = {"nome": "Tatiana Freitas", "cpf": "69800545034", "nascimento": "01/01/1990", "sexo": "Feminino", "email": "a@b", "como_conheceu": "GOOGLE",
         "cep": "01001000", "numero": "1", "complemento": "", "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": ""}
    saida, erro = ferramentas_ia.executar("criar_paciente", e, ctx)
    assert not erro and '"id": 777' in saida and conv["id_paciente_tisaude"] == 777
    # mesmo nome do cadastro do número → reaproveita
    conv2 = {"id": "c2", "id_paciente_tisaude": 4942, "paciente_tisaude_nome": "ARTHUR SPERRY CEZAR FILHO"}
    saida, erro = ferramentas_ia.executar("criar_paciente", {**e, "nome": "Arthur Cezar"}, _ctx(conv2, ts))
    assert '"id": 4942' in saida
    # 27/10/2026: identidade confirmada do pai NÃO faz o cadastro do filho cair no dele
    ts.criar_paciente.return_value = {"id": 778}
    conv4 = {"id": "c4", "nome": "Curti", "id_paciente_tisaude": 101, "paciente_tisaude_nome": "CURTI LOPES", "identidade_confirmada": True}
    ctx4 = _ctx(conv4, ts); ctx4.atualizar = lambda campos: conv4.update(campos)
    filho = {**e, "nome": "Pedro Lopes", "cpf": "39053344705", "nascimento": "01/01/2015", "responsavel": "Curti Lopes", "parentesco_responsavel": "Pai", "cpf_responsavel": "69800545034"}
    saida, erro = ferramentas_ia.executar("criar_paciente", filho, ctx4)
    assert not erro and '"id": 778' in saida and ts.criar_paciente.called
    assert conv4["id_paciente_tisaude"] == 101 and conv4["nome"] == "Curti"            # o pai continua sendo o principal
    assert conv4["pacientes_adicionais"] == [{"id": 778, "nome": "Pedro Lopes"}]
    ts.criar_paciente.reset_mock()
    saida, erro = ferramentas_ia.executar("criar_paciente", filho, ctx4)                 # de novo: reaproveita o do Pedro
    assert '"id": 778' in saida and not ts.criar_paciente.called
    assert "OUTROS PACIENTES" in prompt.contexto_lead(conv4) and "Pedro Lopes (id 778)" in prompt.contexto_lead(conv4)
    # CPF já existe em outro cadastro → adota em vez de duplicar
    ts.buscar_paciente.return_value = {"id": 2301, "nome": "TATIANA FREITAS"}
    conv3 = {"id": "c3"}; ctx3 = _ctx(conv3, ts); ctx3.atualizar = lambda campos: conv3.update(campos)
    saida, erro = ferramentas_ia.executar("criar_paciente", e, ctx3)
    assert not erro and '"id": 2301' in saida and conv3["identidade_confirmada"]


def test_contexto_numero_compartilhado_pede_cpf():
    c = prompt.contexto_lead({"nome": "Tati", "contato": "5511", "pacientes_mesmo_numero": [{"id": 1, "nome": "ARTHUR X"}, {"id": 2, "nome": "CAIO TESTE"}]})
    assert "2 pessoas" in c and "CPF" in c and "buscar_paciente" in c and "Arthur X" in c


def test_numero_teste_com_escrita_real(monkeypatch):
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp, "_cfg_atendimento", lambda: {"modo": "teste", "numeros_teste": ["5511980567117", "5511900000001"],
                                                            "numeros_teste_escrita_real": ["5511980567117"]})
    assert oapp._e_numero_teste("5511980567117") and oapp._escreve_no_tisaude("5511980567117")
    assert oapp._e_numero_teste("5511900000001") and not oapp._escreve_no_tisaude("5511900000001")
    assert not oapp._escreve_no_tisaude("5511999999999")


# ------------------------------------------------------------------ cadastro: alteração (exceto nome/CPF) e nome completo
def test_nome_completo_sem_abreviacoes():
    from celeste.ferramentas.tisaude import nome_completo_valido
    assert nome_completo_valido("Maria Aparecida da Silva")[0]
    assert nome_completo_valido("João e Silva")[0]
    for ruim in ("Tati", "Maria A. Silva", "J Carlos Souza", "MARIA A SILVA"):
        ok, motivo = nome_completo_valido(ruim)
        assert not ok and motivo, ruim


def test_criar_paciente_recusa_nome_abreviado():
    e = {"nome": "Maria A. Silva", "cpf": "69800545034", "nascimento": "01/01/1990", "sexo": "Feminino", "email": "a@b", "como_conheceu": "GOOGLE",
         "cep": "01001000", "numero": "1", "complemento": "", "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": ""}
    saida, erro = ferramentas_ia.executar("criar_paciente", e, _ctx())
    assert erro and "abreviação" in saida


def test_atualizar_paciente_reenvia_registro_inteiro_e_bloqueia_nome_cpf():
    from celeste.ferramentas import tisaude
    ts = tisaude.TiSaude.__new__(tisaude.TiSaude)
    atual = {"cliente": 12054, "id": 6436, "nome": "TESTE IA BIA - APAGAR", "cpf": "27313332785", "nascimento": "1990-01-01", "sexo": "FEMININO",
             "email": "A@B.C", "celular": "11999990000", "idConvenio": 1, "endereco": "RUA X", "n": "886", "complemento": "TESTE IA",
             "bairro": "VILA", "cidade": "SÃO PAULO", "uf": "SP", "cep": "04131000", "indicado": "GOOGLE", "status": 1, "rg": "", "nomemae": "MAE"}
    enviados = {}
    def req(metodo, caminho, *, params=None, data=None, **kw):
        if metodo == "GET" and caminho == "/pacientes":
            return {"data": [dict(atual)]}            # busca por CPF: cadastro ativo
        if metodo == "GET":
            return dict(atual)
        enviados.update(data); return {"id": 6436}
    ts._req = req
    r = ts.atualizar_paciente(6436, {"email": "novo@x.com", "celular": "(11) 98888-7777"})
    assert r["id"] == 6436 and enviados["id"] == 6436                                             # id vai no payload
    assert enviados["email"] == "novo@x.com" and enviados["celular"] == "11988887777"
    assert enviados["nome"] == "TESTE IA BIA - APAGAR" and enviados["cpf"] == "27313332785"       # preservados
    assert enviados["nascimento"] == "01/01/1990" and enviados["sexo"] == "Feminino"             # formatos de entrada
    assert enviados["apt"] == "TESTE IA" and enviados["convenio"] == 1 and enviados["nomemae"] == "MAE"
    assert "status" not in enviados and "cliente" not in enviados
    with pytest.raises(ValueError):
        ts.atualizar_paciente(6436, {"nome": "OUTRO"})
    with pytest.raises(ValueError):
        ts.atualizar_paciente(6436, {"cpf": "1"})          # CPF inválido
    with pytest.raises(ValueError):
        ts.atualizar_paciente(6436, {"nascimento": "1990-01-01"})
    # TI Saúde devolve outro id (criou duplicado) → erro, nunca silencioso
    ts._req = lambda m, c, *, params=None, data=None, **kw: ({"data": [dict(atual)]} if c == "/pacientes" else dict(atual)) if m == "GET" else {"id": 9999}
    with pytest.raises(tisaude.TiSaudeErro):
        ts.atualizar_paciente(6436, {"email": "x@y.z"})
    # cadastro excluído (não aparece na busca) → erro antes de salvar
    ts._req = lambda m, c, *, params=None, data=None, **kw: ({"data": []} if c == "/pacientes" else dict(atual)) if m == "GET" else {"id": 6436}
    with pytest.raises(tisaude.TiSaudeErro):
        ts.atualizar_paciente(6436, {"email": "x@y.z"})


def test_ferramenta_atualizar_cadastro():
    ts = MagicMock(); ts.atualizar_paciente.return_value = {"id": 2301}
    vazio = {"cpf": "", "email": "", "celular": "", "nascimento": "", "sexo": "", "cep": "", "numero": "", "complemento": "", "como_conheceu": "",
             "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": ""}
    # sem paciente identificado
    saida, erro = ferramentas_ia.executar("atualizar_cadastro", {**vazio, "email": "n@x.com"}, _ctx({"id": "c1"}, ts))
    assert erro and "CPF" in saida
    # número compartilhado sem identidade confirmada
    saida, erro = ferramentas_ia.executar("atualizar_cadastro", {**vazio, "email": "n@x.com"},
                                          _ctx({"id": "c1", "id_paciente_tisaude": 4942, "pacientes_mesmo_numero": [{"id": 1, "nome": "A B"}]}, ts))
    assert erro and "vários cadastros" in saida
    # ok: e-mail + endereço por CEP
    conv = {"id": "c1", "id_paciente_tisaude": 2301, "identidade_confirmada": True}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("atualizar_cadastro", {**vazio, "email": "n@x.com", "cep": "01001000", "numero": "10"}, ctx)
    assert not erro and '"ok": true' in saida
    mud = ts.atualizar_paciente.call_args.args[1]
    assert mud["email"] == "n@x.com" and mud["cep"] == "01001000" and mud["n"] == "10" and mud["endereco"] == "R"
    assert conv["cadastro_campos_atualizados"]
    # nada para atualizar
    saida, erro = ferramentas_ia.executar("atualizar_cadastro", vazio, ctx)
    assert erro and "nenhum campo" in saida
    # CPF pode ser atualizado a pedido do lead
    saida, erro = ferramentas_ia.executar("atualizar_cadastro", {**vazio, "cpf": "390.533.447-05"}, ctx)
    assert not erro and ts.atualizar_paciente.call_args.args[1]["cpf"] == "390.533.447-05"


# ------------------------------------------------------------------ modelo e cache
def test_modelo_principal_tem_preco_cadastrado():
    cfg = config.parametros()["modelos"]
    for m in (cfg["conversa"], cfg["conversa_fallback"], cfg["lembretes"], cfg["auxiliar"]):
        assert m in cfg["precos_usd_por_milhao"], m
    assert cfg["conversa"] in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")


def test_aquecer_cache_envia_max_tokens_zero_com_mesmo_prefixo():
    cliente = MagicMock()
    cliente.beta.messages.create.return_value = SimpleNamespace(model="claude-opus-5-5", content=[], stop_reason="max_tokens",
        usage=SimpleNamespace(input_tokens=1, output_tokens=0, cache_read_input_tokens=21000, cache_creation_input_tokens=0))
    m = motor.Motor(cliente=cliente)
    r = m.aquecer("leads_perdidos")
    kw = cliente.beta.messages.create.call_args.kwargs
    assert kw["max_tokens"] == 0 and kw["model"] == config.parametros()["modelos"]["conversa"]
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert kw["system"][0]["text"] == m._system("leads_perdidos")[0]["text"]   # mesmo prefixo da conversa real
    assert kw["tools"] == ferramentas_ia.FERRAMENTAS and ("thinking" in kw) == ("haiku" not in kw["model"])
    assert r["cache_lido"] == 21000 and r["custo_usd"] == round(21000 * 0.2 / 1e6 + 1 * 4 / 1e6, 5)


def test_renderizar_lista_por_id_e_prompt_sem_placeholders():
    import re
    assert prompt.renderizar("{{consultas.dr_lucas.valor_texto}}", config.parametros()) == "R$ 800,00"
    assert prompt.renderizar("{{consultas.dra_luciana.agenda_texto}}", config.parametros()).startswith("de segunda a sexta")
    prompt.camadas_estaveis.cache_clear()
    t = prompt.camadas_estaveis("leads_perdidos")
    assert not re.findall(r"\{\{[^}]+\}\}", t), re.findall(r"\{\{[^}]+\}\}", t)


def test_lembrete_texto_por_etapa():
    from celeste.orquestrador import lembretes_texto as lt
    hor = {"nome": "ana paula", "ultima": {"direcao": "celeste", "texto": "Terei às 15h00 e 16h00. Qual horário melhor lhe atende?"}, "horarios_oferecidos": ["2026-10-13 15:00"]}
    assert lt.texto_lembrete(hor, 1) == "Ana, algum desses horários lhe atende?"
    assert lt.texto_lembrete(hor, 2).startswith("Os agendamentos são realizados por todos os setores")
    cad = {"nome": "ana", "ultima": {"direcao": "celeste", "texto": "Para atualizar seu endereço, me manda o CEP, o número e o complemento"}}
    assert lt.texto_lembrete(cad, 1) == ("Ana, fico no aguardo dos seus dados para fazer a reserva do seu horário! Lembrando que a agenda "
                                         "é bem disputada e, a qualquer momento, o horário pode ser reservado por outro paciente.")
    # 27/11/2026 (caso Erik): "fico no aguardo dos seus dados" também é etapa de cadastro; sem nome, a frase começa em maiúscula
    erik = {"nome": "", "ultima": {"direcao": "celeste", "texto": "Combinado, fico no aguardo dos seus dados para garantir a sua consulta."}}
    assert lt.etapa(erik) == "cadastro" and lt.texto_lembrete(erik, 1).startswith("Fico no aguardo dos seus dados para fazer a reserva")
    # lista antiga de horários na conversa, mas a última mensagem não fala de horário → NÃO é etapa de horários
    velho = {"nome": "tati", "ultima": {"direcao": "celeste", "texto": "Pode desconsiderar minha última mensagem, foi um engano meu, desculpa"}, "horarios_oferecidos": ["2026-10-07 11:00"]}
    assert lt.etapa(velho) == "geral" and lt.texto_lembrete(velho, 1) == "Aguardo seu retorno, Tati! 💛"
    assert lt.texto_lembrete({"nome": "", "ultima": {"direcao": "celeste", "texto": "ok"}}, 1) == "Aguardo seu retorno! 💛"
    # 11/11/2026 (texto da clínica): o 2º lembrete geral é só o nome com interrogação; sem nome, "Olá?"
    assert lt.texto_lembrete(velho, 2) == "Tati?"
    assert lt.texto_lembrete({"nome": "", "ultima": {"direcao": "celeste", "texto": "ok"}}, 2) == "Olá?"
    assert lt.etapa({"ultima": {"direcao": "lead", "texto": "tenho às 15h"}}) == "geral"


def test_lembrete_nao_vai_para_quem_disse_que_volta():
    from celeste.jobs import lembretes
    from datetime import datetime, timedelta, timezone
    agora = datetime.now(timezone.utc)
    base = {"frente": "leads_perdidos", "aberta": True, "modo": "ia", "lembretes_enviados": 0, "ultima_msg_lead_em": agora - timedelta(hours=5),
            "primeira_msg_celeste_em": agora - timedelta(hours=5), "janela_24h_ate": agora + timedelta(hours=19),
            "ultima": {"direcao": "celeste", "tipo": "text", "em": agora - timedelta(hours=3)}}
    assert lembretes.elegivel(dict(base, status="Em conversa"), agora)[0]
    for st in ("Irá nos retornar", "Vamos retornar na data solicitada", "Agora não"):
        assert not lembretes.elegivel(dict(base, status=st), agora)[0]


def test_fechar_assunto_limpa_horarios_oferecidos():
    conv = {"id": "c1", "horarios_oferecidos": ["2026-10-13 15:00"]}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("atualizar_status", {"status": "Irá nos retornar", "data_retorno": ""}, ctx)
    assert not erro and conv["horarios_oferecidos"] == []
def test_prompt_v2_exemplos_e_regras():
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    ex = (config.RAIZ / "knowledge" / "03-exemplos-de-conversas.md").read_text(encoding="utf-8")
    assert "Exemplos de conversas reais" in pr and "Como você conversa: igual às atendentes dos exemplos" in pr
    assert ex.count("### Exemplo") >= 50 and "- **Celeste:**" in ex and "- **Lead:**" in ex
    import re
    assert not re.search(r"(?i)maria fernanda|raiane|@[\w.]+\.|\d{3}\.\d{3}\.\d{3}-\d{2}", ex)   # anonimizado
    for trecho in ("Pedido de cancelamento — UMA tentativa só", "Quando encaminhar à recepção", "Nome completo, sem abreviações",
                   "Alteração de cadastro, a pedido do lead", "só os retornados por `buscar_horarios`", "Qual seria a melhor opção para você?",
                   "Os agendamentos são realizados por todos os setores da clínica", "Não inventa informação", "sinalizar_revisao"):
        assert trecho in pr, trecho
    prompt.camadas_estaveis.cache_clear()
    t = prompt.camadas_estaveis("leads_perdidos")
    assert "### Exemplo 1 —" in t and t.index("### Exemplo 1 —") < t.index("# INSTRUÇÃO DA FRENTE")
    assert not re.findall(r"\{\{[^}]+\}\}", t)


def test_video_e_adiado_para_depois_dos_baloes():
    from celeste.orquestrador import app as oapp
    import inspect
    src = inspect.getsource(oapp.responder)
    # 15/10/2026: 1º balão → mídia → resto do texto; no máximo 3 envios contando a mídia
    assert "videos_pendentes" in src and src.index("_balao(baloes[0], False)") < src.index("\n    _midia()\n") < src.index("for texto in baloes[1:]")
    assert "max_texto = max(1, 3 - n_midia)" in src
    assert oapp.MAX_ARQUIVOS_SEGUIDOS == 2 and "del videos_pendentes[limite_arquivos:]" in src
    assert oapp.MAX_ARQUIVOS_REFERENCIAS == 4 and '"antonella_tosti" in videos_pendentes' in src   # 17/12/2026: fotos/referências = até 3 fotos + Antonella   # 06/11/2026: no máximo 2 arquivos seguidos
    assert 'ArrayUnion([v])' in src and "ArrayRemove" not in src   # 28/10/2026: marca a mídia só depois do envio real


def test_contexto_mostra_consulta_agendada_e_simulada():
    c = prompt.contexto_lead({"nome": "Tati", "contato": "5511", "id_agendamento_tisaude": 47187558,
                              "agendamento": {"data": "2026-10-12", "hora": "11:00", "profissional": "dr_lucas", "status": "Marcado"}})
    assert "CONSULTA AGENDADA (TI Saúde id 47187558), último registro conhecido: segunda-feira, 12/10/2026 às 11:00 com Dr. Lucas Vieira" in c
    assert "NUNCA deduza" in c and "consultar_agendamento" in c
    s = prompt.contexto_lead({"nome": "Tati", "contato": "5511", "id_agendamento_tisaude": 951836, "agendamento": {"data": "2026-10-13", "hora": "10:00", "profissional": "dr_lucas"}})
    assert "SIMULAÇÃO DE TESTE" in s and "NÃO existe no TI Saúde real" in s


def test_consultar_agendamento_le_o_tisaude():
    ts = MagicMock(); ts.detalhe_agendamento.return_value = {"id": 47187558, "data": "2026-10-12", "hora": "11:00:00", "status": 0, "idCalendario": 36}
    conv = {"id": "c1", "id_agendamento_tisaude": 47187558, "agendamento": {"data": "2026-10-13", "hora": "10:00", "profissional": "dr_lucas"}}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("consultar_agendamento", {}, ctx)
    assert not erro and '"data": "2026-10-12"' in saida and '"hora": "11:00"' in saida and '"status": "Marcado"' in saida and "Dr. Lucas Vieira" in saida
    assert conv["agendamento"]["data"] == "2026-10-12"
    ts.detalhe_agendamento.return_value = {"id": 47187558, "data": "2026-10-12", "hora": "11:00:00", "status": -2, "idCalendario": 36}
    saida, erro = ferramentas_ia.executar("consultar_agendamento", {}, ctx)
    assert '"agendada": false' in saida and "Desmarcado" in saida
    saida, erro = ferramentas_ia.executar("consultar_agendamento", {}, _ctx({"id": "c2"}, ts))
    assert '"agendada": false' in saida


def test_buscar_horarios_so_depende_da_agenda():
    from celeste.ferramentas import tisaude
    from datetime import date, timedelta
    ts = tisaude.TiSaude.__new__(tisaude.TiSaude)
    ts._ocupados = lambda prof, de, ate: set()
    ts._grade_livre = lambda prof, dia: ["11:00:00"]       # a grade devolve horário até em sábado e domingo: a agenda manda
    sabado = date.today() + timedelta(days=1)              # próximo sábado no futuro (01/11/2026: datas fixas ficaram no passado e o teste quebrou)
    while sabado.weekday() != 5:
        sabado += timedelta(days=1)
    livres = ts.buscar_horarios("dr_lucas", dias=3, a_partir_de=sabado)   # sábado, domingo, segunda
    assert {l["data"] for l in livres} >= {(sabado + timedelta(days=i)).isoformat() for i in range(3)}
    assert "feriados" not in config.parametros()


def test_criar_paciente_dados_genericos_sem_cpf():
    ts = MagicMock(); ts.buscar_paciente.return_value = None; ts.criar_paciente.return_value = {"id": 6519}
    conv = {"id": "c1"}; ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    e = {"nome": "Maria Aparecida Souza", "cpf": "", "nascimento": "", "sexo": "Feminino", "email": "", "como_conheceu": "", "cep": "", "numero": "",
         "complemento": "", "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": "", "dados_genericos": True}
    ctx.viacep = lambda cep: {"endereco": "AV REP DO LIBANO", "bairro": "VILA NOVA CONCEICAO", "cidade": "SAO PAULO", "uf": "SP"} if cep == "04502001" else {}
    saida, erro = ferramentas_ia.executar("criar_paciente", e, ctx)
    assert not erro and '"id": 6519' in saida and "dados genéricos" in saida and "No dia da consulta" in saida
    d = ts.criar_paciente.call_args.args[0]
    assert d["cpf"] == "" and d["nascimento"] == "" and d["email"] == "ATUALIZAR111@GMAIL.COM" and d["indicado"] == "DRA. LUCIANA PASSONI"
    # 10/12/2026 (usuário): endereço em branco, nunca o da clínica
    assert d["cep"] == "" and d["n"] == "" and d["endereco"] == "" and d["cidade"] == "" and d["uf"] == ""
    assert conv["cadastro_generico"] is True and not ts.buscar_paciente.called
    # sem a flag, CPF vazio é recusado
    saida, erro = ferramentas_ia.executar("criar_paciente", {**e, "dados_genericos": False}, _ctx({"id": "c2"}, ts))
    assert erro and "CPF não informado" in saida


def test_tisaude_criar_paciente_sem_cpf_omite_campo():
    from celeste.ferramentas import tisaude
    ts = tisaude.TiSaude.__new__(tisaude.TiSaude)
    enviados = {}
    ts._req = lambda m, c, *, params=None, data=None, **kw: (enviados.update(data) or {"id": 6519})
    ts.buscar_paciente = lambda **kw: (_ for _ in ()).throw(AssertionError("não deve buscar CPF vazio"))
    r = ts.criar_paciente({"nome": "Maria Souza", "cpf": "", "nascimento": "01/01/2001", "sexo": "Feminino", "celular": "5511999990000", "email": "a@b",
                           "indicado": "DRA. LUCIANA PASSONI", "cep": "04502001", "n": "886", "endereco": "AV", "bairro": "B", "cidade": "C", "uf": "SP"})
    assert r["id"] == 6519 and "cpf" not in enviados and enviados["nome"] == "MARIA SOUZA"


def test_atualizar_paciente_cpf_novo_checa_duplicidade():
    from celeste.ferramentas import tisaude
    ts = tisaude.TiSaude.__new__(tisaude.TiSaude)
    atual = {"id": 6519, "nome": "TESTE", "cpf": "", "nascimento": "2001-01-01", "sexo": "FEMININO", "email": "A@B.C", "celular": "11999990002",
             "idConvenio": 1, "endereco": "AV", "n": "886", "complemento": "", "bairro": "B", "cidade": "C", "uf": "SP", "cep": "04502001", "indicado": "X", "status": 1}
    enviados = {}
    def req(m, c, *, params=None, data=None, **kw):
        if m == "GET" and c == "/pacientes":
            return {"data": [{"id": 999, "nome": "OUTRA PESSOA", "cpf": "12345678909"}] if params.get("busca") == "12345678909" else []}
        if m == "GET":
            return dict(atual)
        enviados.update(data); return {"id": 6519}
    ts._req = req
    r = ts.atualizar_paciente(6519, {"cpf": "390.533.447-05"})      # preenche CPF vazio
    assert r["id"] == 6519 and enviados["cpf"] == "39053344705" and enviados["id"] == 6519
    with pytest.raises(tisaude.TiSaudeErro):
        ts.atualizar_paciente(6519, {"cpf": "12345678909"})           # pertence a outro cadastro


@pytest.mark.parametrize("entrada,esperado", [
    ("Conferi agora no sistema: não tem nenhuma consulta marcada.", "Conferi agora no sistema, não tem nenhuma consulta marcada."),
    ("Terei às 15:00 ou às 16:00.", "Terei às 15:00 ou às 16:00."),
    ("📍 Endereço: Avenida República do Líbano, 886", "📍 Endereço: Avenida República do Líbano, 886"),
    ("Me passa, por gentileza:\n\n🔹 CEP", "Me passa, por gentileza:\n\n🔹 CEP"),
])
def test_limpar_pontuacao_dois_pontos(entrada, esperado):
    assert motor.limpar_pontuacao(entrada) == esperado


def test_classificar_botao_t1():
    from celeste.orquestrador import app as oapp
    assert oapp.classificar_botao_consulta("Confirmar presença", "Confirmar presença") == "confirmar_presenca"
    assert oapp.classificar_botao_consulta(None, "confirmar presença") == "confirmar_presenca"
    assert oapp.classificar_botao_consulta("Preciso remarcar", "Preciso remarcar") is None
    assert oapp.classificar_botao_t1("Agora não", "Agora não") == "agora_nao"
    assert oapp.classificar_botao_t1("agora não", None) == "agora_nao"
    assert oapp.classificar_botao_t1("nao_quero_continuar", "Não quero continuar") == "sair"
    assert oapp.classificar_botao_t1(None, "Não quero continuar") == "sair"
    assert oapp.classificar_botao_t1("Pode encerrar", "Pode encerrar") == "encerrar"
    assert oapp.classificar_botao_t1("Encerrar solicitação", "Encerrar solicitação") == "encerrar"   # T4 v2 (03/11/2026)
    assert oapp.classificar_botao_t1("Sim, tenho interesse", "Sim, tenho interesse") is None        # segue para a Celeste
    assert oapp.classificar_botao_t1("Quero continuar", "Quero continuar") is None
    assert oapp.classificar_botao_t1("Não tenho interesse", "Não tenho interesse") == "sair"   # T1 de 28/10/2026
    assert oapp.classificar_botao_t1("Não quero receber", "Não quero receber") == "sair"
    assert oapp.classificar_botao_t1("Quero agendar uma consulta", "Quero agendar uma consulta") is None
    assert oapp.classificar_botao_t1(None, "não tenho interesse em nada disso") is None   # texto escrito vai para a Celeste
    assert oapp.classificar_botao_t1(None, "oi") is None
    assert oapp.classificar_botao_t1("Quero ver o vídeo", "Quero ver o vídeo") == "quero_video"   # T2 de 29/10/2026

def test_atualizar_status_nao_e_lead_encerra_e_sai_dos_lembretes():
    """07/11/2026 (clínica): fornecedor/empresa/engano -> 'Não é lead': conversa fechada, fora dos lembretes e da esteira."""
    from datetime import datetime as _dt, timezone as _tz
    from celeste.jobs import lembretes, disparos
    conv = {"id": "c1", "frente": "leads_perdidos", "aberta": True, "status": "Em conversa"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    s, e = ferramentas_ia.executar("atualizar_status", {"status": "Não é lead", "data_retorno": ""}, ctx)
    assert not e and conv["status"] == "Não é lead" and conv["aberta"] is False and conv["nao_lead"] is True
    enum = next(t for t in ferramentas_ia.FERRAMENTAS if t["name"] == "atualizar_status")["input_schema"]["properties"]["status"]["enum"]
    assert "Não é lead" in enum and "Não é lead" in config.parametros()["leads_perdidos"]["status_ia"]
    assert config.parametros()["leads_perdidos"]["recontato_por_status_ia"]["Não é lead"] is None
    assert "Não é lead" in lembretes.STATUS_FINAIS
    aberta = dict(conv, aberta=True, modo="ia", ultima={"direcao": "celeste", "tipo": "text", "em": _dt(2026, 1, 1, tzinfo=_tz.utc)}, primeira_msg_celeste_em=1)
    assert not lembretes.elegivel(aberta, _dt(2026, 1, 2, tzinfo=_tz.utc))[0]


def test_responder_agora_nao_acolhe_sem_pedir_motivo_nem_botao(monkeypatch):
    """06/11/2026 (clínica): o 'Agora não' recebe acolhimento fixo em texto, sem pergunta e sem botão de saída; status 'Agora não'."""
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp, "_espelhar_lead", lambda conv: None)
    mt, ref = MagicMock(), MagicMock()
    mt.enviar_texto.return_value = "wamid-t"
    conv = {"id": "c1", "contato": "5511999990000", "nome": "Vanessa Silva"}
    r = oapp._responder_agora_nao(ref, conv, mt)
    texto = mt.enviar_texto.call_args[0][1]
    assert r["fluxo"] == "t1_agora_nao" and texto.startswith("Tudo bem, Vanessa! Sem pressa.") and "motivo" not in texto and "dificultando" not in texto
    assert not mt.enviar_botoes_resposta.called and conv["status"] == "Agora não" and conv["ultima"]["tipo"] == "text"
    conv2 = {"id": "c2", "contato": "5511999990001"}
    oapp._responder_agora_nao(ref, conv2, mt)
    assert mt.enviar_texto.call_args[0][1].startswith("Tudo bem! Sem pressa.")   # sem nome: sem vírgula sobrando



def test_botao_quero_video_manda_o_video_do_template(monkeypatch):
    from datetime import datetime, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp, "SIMULAR_DELAY", False)
    monkeypatch.setattr(oapp, "_espelhar_lead", lambda conv: None)
    tpl = SimpleNamespace(to_dict=lambda: {"direcao": "template", "codigo": "T2", "recebido_em": datetime(2026, 10, 29, tzinfo=timezone.utc)})
    msgs = MagicMock(); msgs.where.return_value.stream.return_value = [tpl]
    ref = MagicMock(); ref.collection.return_value = msgs
    assert oapp.video_do_template(ref) == "dra_luciana"
    mt = MagicMock(); mt.enviar_video_link.return_value = "wv"; mt.enviar_texto.return_value = "wt"
    conv = {"id": "c1", "contato": "5511", "status": "Template enviado (2°)"}
    r = oapp._responder_quero_video(ref, conv, mt)
    assert r["fluxo"] == "t2_quero_video" and r["enviado"] == 2 and r["video"] == "dra_luciana"
    assert mt.enviar_video_link.call_args[0][1].endswith("/dra_luciana.mp4")
    assert mt.enviar_texto.call_args[0][1] == "Assista com calma e depois me conta o que achou! 😊"
    assert conv["status"] == "Em conversa"


def test_botao_quero_video_tenta_de_novo_quando_mktzap_recusa_pela_janela(monkeypatch):
    from datetime import datetime, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp, "SIMULAR_DELAY", False)
    monkeypatch.setattr(oapp, "_espelhar_lead", lambda conv: None)
    esperas = []
    monkeypatch.setattr(oapp.time, "sleep", lambda s: esperas.append(s))
    tpl = SimpleNamespace(to_dict=lambda: {"direcao": "template", "codigo": "T2", "recebido_em": datetime(2026, 12, 10, tzinfo=timezone.utc)})
    msgs = MagicMock(); msgs.where.return_value.stream.return_value = [tpl]
    ref = MagicMock(); ref.collection.return_value = msgs
    mt = MagicMock(); mt.enviar_texto.return_value = "wt"
    recusa = RuntimeError("HTTP 403 {'description': 'O envio da mensagem não pode ser realizado devido a finalização da janela de conversa livre da Meta.'}")
    mt.enviar_video_link.side_effect = [recusa, recusa, "wv"]
    conv = {"id": "c1", "contato": "5511", "status": "Template enviado (2°)"}
    r = oapp._responder_quero_video(ref, conv, mt)
    assert r["enviado"] == 2 and mt.enviar_video_link.call_count == 3 and esperas == [5, 10]
    assert not any((c.args[0] or {}).get("revisar") for c in ref.set.call_args_list)
    # outro erro: não insiste, marca para revisar
    mt.enviar_video_link.reset_mock(); mt.enviar_video_link.side_effect = RuntimeError("HTTP 500"); esperas.clear()
    r = oapp._responder_quero_video(ref, {"id": "c2", "contato": "5522"}, mt)
    assert r["enviado"] == 1 and mt.enviar_video_link.call_count == 1 and esperas == []
    assert any((c.args[0] or {}).get("revisar") for c in ref.set.call_args_list)


def test_mensagem_que_chega_durante_o_botao_e_respondida(monkeypatch):
    """10/12/2026 (caso Mari): 'Quero ver o vídeo' e, segundos depois, 'Fica aonde a clínica?' — a pergunta não pode ficar sem resposta."""
    from datetime import datetime, timedelta, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    t0 = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    msgs = [
        {"id": "b", "direcao": "lead", "botao": "Quero ver o vídeo", "recebido_em": t0, "gravado_em": t0},
        {"id": "v", "direcao": "celeste", "tipo": "video", "recebido_em": t0 + timedelta(seconds=6)},
        {"id": "q", "direcao": "lead", "texto": "Fica aonde a clínica mesmo?", "recebido_em": t0 + timedelta(seconds=12), "gravado_em": t0 + timedelta(seconds=12)},
        {"id": "t", "direcao": "celeste", "texto": "Assista com calma", "recebido_em": t0 + timedelta(seconds=13)},
    ]
    gravados = {}
    ref = MagicMock()
    ref.collection.return_value.document.side_effect = lambda i: SimpleNamespace(set=lambda d, merge=True, i=i: gravados.setdefault(i, {}).update(d))
    ref.get.return_value.to_dict.return_value = {"debounce_versao": "v2"}
    monkeypatch.setattr(oapp, "_ultimas_mensagens", lambda ref, n=15: [{**m, **gravados.get(m["id"], {})} for m in msgs])
    chamadas = []
    monkeypatch.setattr(oapp, "responder", lambda p: chamadas.append(p) or {"ok": True, "enviado": 1})
    r = oapp._responder_o_que_chegou_durante_o_botao(ref, oapp.Pedido(conversa_id="c1", versao="v1"), t0 + timedelta(seconds=2), {"ok": True, "fluxo": "t2_quero_video"})
    assert gravados["v"]["lido_em"] == gravados["t"]["lido_em"] == t0 + timedelta(seconds=2)   # as respostas fixas marcam o que leram
    assert gravados["q"]["recebido_em"] > msgs[3]["recebido_em"]                                 # a pergunta vai para depois do texto fixo
    assert chamadas and chamadas[0].versao == "v2" and r["depois_do_botao"]["enviado"] == 1
    # nada chegou durante o botão: não chama o modelo
    msgs[:] = msgs[:2]; gravados.clear(); chamadas.clear()
    r = oapp._responder_o_que_chegou_durante_o_botao(ref, oapp.Pedido(conversa_id="c1", versao="v1"), t0 + timedelta(seconds=2), {"ok": True})
    assert not chamadas and "depois_do_botao" not in r


def test_duas_respostas_em_paralelo_so_a_primeira_encerra(monkeypatch):
    """11/12/2026 (caso Ronaldo): duas mensagens em 5 s, duas respostas geradas ao mesmo tempo, dois avisos de passagem e duas transferências."""
    from datetime import datetime, timedelta, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp.firestore, "transactional", lambda f: f)
    estado = {"modo": "ia", "aberta": True}
    ref = MagicMock(); ref.get.side_effect = lambda transaction=None: SimpleNamespace(to_dict=lambda: dict(estado))
    tx = MagicMock(); tx.set.side_effect = lambda r, d, merge=True: estado.update(d)
    monkeypatch.setattr(oapp, "db", SimpleNamespace(transaction=lambda: tx))
    t0 = datetime.now(timezone.utc) - timedelta(seconds=10)
    # as duas encaminharam (a ferramenta já gravou aberta=False nas duas): a 1ª envia e marca, a 2ª desiste
    estado["aberta"] = False
    assert oapp._outra_resposta_assumiu(ref, {"aberta": False}, "v1", True, t0) is None
    assert estado["encerramento"]["versao"] == "v1"
    assert "já encerrou" in oapp._outra_resposta_assumiu(ref, {"aberta": False}, "v2", True, t0 + timedelta(seconds=5))
    assert oapp._outra_resposta_assumiu(ref, {"aberta": False}, "v1", True, t0) is None            # nova tentativa da mesma tarefa passa
    # a 1ª já fez a passagem (modo humano): a 2ª não envia nem transfere de novo
    estado["modo"] = "humano"
    assert "modo IA" in oapp._outra_resposta_assumiu(ref, {"aberta": False}, "v2", True, t0 + timedelta(seconds=5))
    assert "modo IA" in oapp._outra_resposta_assumiu(ref, {"aberta": True}, "v3", False, t0)
    # resposta comum gerada enquanto outra registrava o opt-out: não envia
    estado.update({"modo": "ia", "aberta": False})
    assert "encerrada por outra" in oapp._outra_resposta_assumiu(ref, {"aberta": True}, "v3", False, t0)
    # resposta comum que ela mesma fechou a conversa ("Não é lead"): envia
    assert oapp._outra_resposta_assumiu(ref, {"aberta": False}, "v3", False, t0) is None
    # encerramento antigo (antes de esta resposta começar) não trava: o lead saiu, voltou e agora é encaminhado
    estado.update({"aberta": True, "encerramento": {"versao": "v1", "em": t0 - timedelta(minutes=3)}})
    assert oapp._outra_resposta_assumiu(ref, {"aberta": False}, "v9", True, t0) is None
    assert estado["encerramento"]["versao"] == "v9"
    # conversa aberta e em modo IA: resposta comum segue
    estado.update({"aberta": True, "modo": "ia"})
    assert oapp._outra_resposta_assumiu(ref, {"aberta": True}, "v10", False, t0) is None
    # erro na transação: na dúvida, envia
    monkeypatch.setattr(oapp, "db", SimpleNamespace(transaction=MagicMock(side_effect=RuntimeError("fora do ar"))))
    assert oapp._outra_resposta_assumiu(ref, {"aberta": True}, "v11", True, t0) is None


def test_so_uma_tarefa_responde_cada_mensagem(monkeypatch):
    """10/12/2026 (caso Simone): duas tarefas leram o mesmo clique e mandaram o vídeo duas vezes."""
    from datetime import datetime, timedelta, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp.firestore, "transactional", lambda f: f)
    estado = {}
    ref = MagicMock(); ref.get.side_effect = lambda transaction=None: SimpleNamespace(to_dict=lambda: dict(estado))
    tx = MagicMock(); tx.set.side_effect = lambda r, d, merge=True: estado.update(d)
    monkeypatch.setattr(oapp, "db", SimpleNamespace(transaction=lambda: tx))
    assert oapp._reivindicar_resposta(ref, "wB", "v1") is True        # 1ª tarefa marca o clique
    assert oapp._reivindicar_resposta(ref, "wB", "v2") is False       # 2ª tarefa, mesmo clique: desiste
    assert oapp._reivindicar_resposta(ref, "wB", "v1") is True        # nova tentativa da mesma tarefa passa
    assert oapp._reivindicar_resposta(ref, "wC", "v3") is True        # mensagem nova do lead: responde
    estado["respondendo"] = {"wamid": "wC", "versao": "v3", "em": datetime.now(timezone.utc) - timedelta(minutes=11)}
    assert oapp._reivindicar_resposta(ref, "wC", "v4") is True        # marca vencida não trava
    assert oapp._reivindicar_resposta(ref, None, "v5") is True


def test_lead_que_volta_a_falar_cancela_o_retorno_combinado(monkeypatch):
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    espelhados = []
    monkeypatch.setattr(oapp, "_espelhar_lead", lambda conv: espelhados.append(dict(conv)))
    ref = MagicMock()
    conv = {"id": "c1", "contato": "5511", "status": "Vamos retornar na data solicitada", "proximo_recontato_em": "2026-11-02T08:30"}
    assert oapp._cancelar_retorno_se_lead_voltou(ref, conv) is True
    assert conv["status"] == "Em conversa" and conv["proximo_recontato_em"] is None and conv["retorno_cancelado_em"]
    gravado = ref.set.call_args[0][0]
    assert gravado["status"] == "Em conversa" and gravado["proximo_recontato_em"] is None
    assert espelhados and espelhados[0]["proximo_recontato_em"] is None   # o lead sai da fila do job de retornos
    # qualquer outro status não é tocado
    outra = {"id": "c2", "contato": "5522", "status": "Em conversa"}
    assert oapp._cancelar_retorno_se_lead_voltou(ref, outra) is False and ref.set.call_count == 1


def test_botoes_resposta_payload():
    from celeste.ferramentas import meta as m
    cli = m.Meta.__new__(m.Meta); enviados = {}
    cli._post = lambda caminho, corpo: (enviados.update(corpo) or {"messages": [{"id": "wamid-b"}]})
    assert cli.enviar_botoes_resposta("5511", "texto", [("nao_quero_continuar", "Não quero continuar")]) == "wamid-b"
    btn = enviados["interactive"]["action"]["buttons"][0]["reply"]
    assert enviados["interactive"]["type"] == "button" and btn["id"] == "nao_quero_continuar" and btn["title"] == "Não quero continuar" and len(btn["title"]) <= 20


def test_t1_tem_botoes_e_textos_do_fluxo():
    from celeste.jobs import templates_texto as tt
    assert tt.TEMPLATES["T1"]["botoes"] == ["Sim, pode continuar", "Não tenho interesse"]   # 07/12/2026: T1 do número oficial
    assert "Não tenho interesse" in config.parametros()["t1_botoes"]["sair_outros_rotulos"]
    b = config.parametros()["t1_botoes"]
    assert len(b["sair_rotulo"]) <= 20 and "{nome}" in b["agora_nao_texto"] and "{nome}" in b["sair_texto"]


def test_haiku_sem_thinking_nem_fallback_do_servidor():
    cliente = MagicMock()
    cliente.beta.messages.create.return_value = SimpleNamespace(model="x", content=[], stop_reason="max_tokens",
        usage=SimpleNamespace(input_tokens=1, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    m = motor.Motor(cliente=cliente)
    m._criar("claude-haiku-5-5", [], [{"role": "user", "content": "."}], max_tokens=0)
    kw = cliente.beta.messages.create.call_args.kwargs
    assert "thinking" not in kw and "betas" not in kw and "fallbacks" not in kw
    m._criar("claude-opus-5-5", [], [{"role": "user", "content": "."}], max_tokens=0)
    kw = cliente.beta.messages.create.call_args.kwargs
    assert kw["thinking"] == {"type": "adaptive"} and kw["fallbacks"] == "default"


def test_buscar_horarios_oferece_2_do_dia_pedido_e_acumula_oferecidos():
    livres = [{"data": "2026-10-15", "hora": h} for h in ("13:00", "14:00", "15:00", "16:00")]
    livres += [{"data": "2026-10-16", "hora": "13:00"}, {"data": "2026-10-19", "hora": "13:00"}]
    assert ferramentas_ia.selecionar_opcoes(livres, 2) == livres[:2]   # 22/10/2026: 2 do dia pedido
    assert ferramentas_ia.selecionar_opcoes(livres[3:], 2) == [livres[3], livres[4]]   # dia com 1 vaga completa com o seguinte
    assert ferramentas_ia.selecionar_opcoes(livres[:1], 2) == livres[:1]
    ts = MagicMock(); ts.buscar_horarios.return_value = livres
    conv = {"id": "c1", "frente": "leads_perdidos", "horarios_oferecidos": ["2026-10-14 10:00"]}
    ctx = _ctx(conv, ts=ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dra_luciana", "a_partir_de": "", "dias": 14}, ctx)
    d = __import__("json").loads(saida)
    assert not erro and len(d["livres"]) == 2 and d["ha_mais_no_periodo"] and not d["dia_pedido_sem_vaga"]
    assert conv["horarios_oferecidos"] == ["2026-10-14 10:00", "2026-10-15 13:00", "2026-10-15 14:00"]
    # dia pedido sem vaga: devolve o dia mais próximo e sinaliza
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dra_luciana", "a_partir_de": "2026-10-14", "dias": 14}, ctx)
    d = __import__("json").loads(saida)
    assert not erro and d["dia_pedido_sem_vaga"] and "não tem vaga" in d["aviso"]


def test_separar_baloes_limita_a_tres():
    sep = chr(10) + "---" + chr(10)
    partes = motor.separar_baloes(sep.join(["Um.", "Dois.", "Três.", "Quatro.", "Cinco."]))
    assert len(partes) == 3 and partes[:2] == ["Um.", "Dois."]
    assert partes[2] == "Três." + chr(10) * 2 + "Quatro." + chr(10) * 2 + "Cinco."


def test_referencias_codigo_vira_link_e_link_digitado_errado_e_corrigido():
    from celeste.orquestrador import referencias
    cat = referencias.catalogo()
    assert len(cat) >= 40 and cat["artigo-fapd"].endswith("microgra-1102219.html") and cat["instagram-dra"].endswith("/dralupassoni/")
    assert referencias.resolver("Olha: [[ref:metropoles-queda-por-dia]] 😊") == "Olha: " + cat["metropoles-queda-por-dia"] + " 😊"
    assert referencias.resolver("Veja [[ref:nao-existe]] aqui") == "Veja aqui"          # código desconhecido nunca vira link inventado
    errado = cat["artigo-fapd"].replace("single-injection", "single-installation")       # incidente de 14/10: slug redigitado
    assert referencias.resolver("o certo é este, " + errado + ".") == "o certo é este, " + cat["artigo-fapd"] + "."
    assert referencias.resolver("https://www.google.com/x") == "https://www.google.com/x"   # domínio desconhecido fica como está


def test_enviar_texto_liga_previa_so_quando_ha_link():
    from celeste.ferramentas import meta
    m = meta.Meta.__new__(meta.Meta); chamadas = []
    m._post = lambda caminho, corpo: (chamadas.append(corpo), {"messages": [{"id": "w1"}]})[1]
    m.enviar_texto("55", "Oi, tudo bem?"); m.enviar_texto("55", "Olha: https://vogue.globo.com/x")
    assert chamadas[0]["text"]["preview_url"] is False and chamadas[1]["text"]["preview_url"] is True


def test_catalogo_de_videos_bate_com_a_ferramenta():
    cfg = config.parametros()
    enum = next(t for t in ferramentas_ia.FERRAMENTAS if t["name"] == "enviar_video")["input_schema"]["properties"]["video"]["enum"]
    assert set(enum) == set(cfg["videos"]) and len(enum) >= 18
    for chave, v in cfg["videos"].items():
        assert v["url"].endswith(f"/{chave}.mp4") and v["descricao"] and v["quando"], chave
    assert not set(cfg["videos_rotinas"]) & set(cfg["videos"])


def test_limitar_emojis_deixa_so_um_por_resposta():
    b = motor.limitar_emojis(["Sem problemas, Tadeu! 😊 Ficou mais alguma dúvida? 😊", "Combinado! 💛 Até lá 😊"])
    assert b == ["Sem problemas, Tadeu! 😊 Ficou mais alguma dúvida?", "Combinado! Até lá"]
    assert motor.limitar_emojis(["Oi, tudo bem?"]) == ["Oi, tudo bem?"]
    assert motor.limitar_emojis(["💛"]) == ["💛"] and motor.limitar_emojis(["Oi 💛", "💛"]) == ["Oi 💛"]


def test_abertura_extrai_texto_do_turno_em_string_ou_blocos():
    from celeste.orquestrador import app as oapp
    import inspect
    src = inspect.getsource(oapp.responder)
    assert "isinstance(conteudo, str)" in src   # 15/10: o histórico compacta turnos só-texto em string; a extração precisa aceitar os dois


def test_abertura_sem_modelo_reconhece_so_cumprimento():
    from celeste.orquestrador import abertura
    for t in ("Oi", "oi!", "Olá", "olá, tudo bem?", "Bom dia", "Boa tarde!!", "oi celeste", "Oi 😊", "boa noite, Celeste"):
        assert abertura.e_saudacao_solta(t), t
    for t in ("Oi, gostaria de mais informações", "bom dia, quanto custa a consulta?", "", "quero agendar", "oi meu cabelo está caindo"):
        assert not abertura.e_saudacao_solta(t), t
    # a apresentação não muda com o cumprimento do lead (decisão da clínica, 15/10/2026)
    for t in ("Bom dia", "oi", "olá celeste", "boa noite"):
        b = abertura.baloes_abertura("tadeu lopes", t)
        assert b == ["Olá, Tadeu, tudo bem?", "É um prazer falar com você, aqui é a Celeste, concierge da Passoni Clinic, e estou aqui para te ajudar! 💛"]
    assert abertura.baloes_abertura("", "oi")[0] == "Olá, tudo bem?"


def test_enviar_antes_e_depois_tratamento_config_e_uma_vez():
    conv = {"id": "c1", "frente": "leads_perdidos"}; pend = []
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos); ctx.enviar_imagem = lambda d: (pend.append(d), "adiado")[1]
    # uma foto por pedido; a 2ª chamada manda a próxima; quando acabam, avisa (Fotona tem 2 fotos)
    s1, e1 = ferramentas_ia.executar("enviar_antes_e_depois_tratamento", {"tratamento": "fotona_capilar"}, ctx)
    s2, e2 = ferramentas_ia.executar("enviar_antes_e_depois_tratamento", {"tratamento": "fotona_capilar"}, ctx)
    s3, e3 = ferramentas_ia.executar("enviar_antes_e_depois_tratamento", {"tratamento": "fotona_capilar"}, ctx)
    assert not e1 and not e2 and pend == ["tratamento:fotona_capilar:04-fotona-capilar.jpg", "tratamento:fotona_capilar:12-fotona-capilar.jpg"]
    assert conv["fotos_enviadas"] == ["04-fotona-capilar.jpg", "12-fotona-capilar.jpg"] and "não há mais fotos" in s3
    # 'geral' percorre os tratamentos da lista geral, uma foto por vez
    conv2 = {"id": "c2", "frente": "leads_perdidos"}; pend2 = []
    ctx2 = _ctx(conv2); ctx2.atualizar = lambda campos: conv2.update(campos); ctx2.enviar_imagem = lambda d: (pend2.append(d), "adiado")[1]
    ferramentas_ia.executar("enviar_antes_e_depois_tratamento", {"tratamento": "geral"}, ctx2)
    assert len(pend2) == 1 and pend2[0].startswith("tratamento:microinfusao_de_medicamentos:")
    cfg = config.parametros()["antes_e_depois_tratamentos"]
    enum = next(t for t in ferramentas_ia.FERRAMENTAS if t["name"] == "enviar_antes_e_depois_tratamento")["input_schema"]["properties"]["tratamento"]["enum"]
    assert set(enum) == set(cfg["tratamentos"]) | {"geral"} and all(t in cfg["tratamentos"] for t in cfg["geral"])
    assert "{tratamento}" in cfg["legenda"] and all(d["arquivos"] for d in cfg["tratamentos"].values())


def test_enviar_antes_e_depois_uma_vez_por_doenca_e_config_consistente():
    conv = {"id": "c1", "frente": "leads_perdidos"}
    pend = []
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos); ctx.enviar_imagem = lambda d: (pend.append(d), "adiado")[1]
    s1, e1 = ferramentas_ia.executar("enviar_antes_e_depois", {"doenca": "efluvio_telogeno"}, ctx)
    s2, e2 = ferramentas_ia.executar("enviar_antes_e_depois", {"doenca": "efluvio_telogeno"}, ctx)
    s3, e3 = ferramentas_ia.executar("enviar_antes_e_depois", {"doenca": "efluvio_telogeno"}, ctx)
    assert not e1 and not e2 and pend == ["doenca:efluvio_telogeno:16-efluvio-telogeno-a.jpg", "doenca:efluvio_telogeno:16-efluvio-telogeno-b.jpg"]
    assert conv["fotos_enviadas"] == ["16-efluvio-telogeno-a.jpg", "16-efluvio-telogeno-b.jpg"] and "não há mais fotos" in s3
    cfg = config.parametros()["antes_e_depois"]
    enum = next(t for t in ferramentas_ia.FERRAMENTAS if t["name"] == "enviar_antes_e_depois")["input_schema"]["properties"]["doenca"]["enum"]
    assert set(enum) == set(cfg["doencas"]) and all(d["arquivos"] for d in cfg["doencas"].values())
    assert "{doenca}" in cfg["legenda"]


def test_enviar_imagem_referencia_sexo_atlas_e_uma_vez_por_imagem():
    """06/11/2026: imagem composta inteira; homem -> masculina, mulher -> feminina; atlas para as raras; posição devolvida ao modelo."""
    conv = {"id": "c1", "frente": "leads_perdidos"}
    pend = []
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos); ctx.enviar_imagem = lambda d: (pend.append(d), "adiado")[1]
    s1, e1 = ferramentas_ia.executar("enviar_imagem_referencia", {"doenca": "alopecia_areata", "sexo": "feminino"}, ctx)
    assert not e1 and pend == ["referencia:doencas_comuns_feminina:doencas-comuns-feminina.jpg"] and "a do meio, em cima" in s1 and "não confirme" in s1.lower()
    s2, e2 = ferramentas_ia.executar("enviar_imagem_referencia", {"doenca": "psoriase_couro_cabeludo", "sexo": "feminino"}, ctx)
    assert "já foi enviada" in s2 and "a de baixo, à direita" in s2 and len(pend) == 1      # mesma imagem: só aponta a posição
    ferramentas_ia.executar("enviar_imagem_referencia", {"doenca": "alopecia_areata", "sexo": "masculino"}, ctx)
    ferramentas_ia.executar("enviar_imagem_referencia", {"doenca": "tinea_capitis", "sexo": "feminino"}, ctx)
    ferramentas_ia.executar("enviar_imagem_referencia", {"doenca": "alopecia_por_tracao", "sexo": "feminino"}, ctx)
    assert [d.split(":")[1] for d in pend] == ["doencas_comuns_feminina", "doencas_comuns_masculina", "doencas_especificas", "atlas"]
    assert conv["imagens_referencia_enviadas"] == [d.split(":")[2] for d in pend]
    cfg = config.parametros()["imagens_referencia"]
    enum = next(t for t in ferramentas_ia.FERRAMENTAS if t["name"] == "enviar_imagem_referencia")["input_schema"]["properties"]["doenca"]["enum"]
    assert set(enum) == set(cfg["doencas"]) and len(enum) == 36
    assert all(d["imagem"] in ("comuns", "doencas_especificas", "atlas") and d["posicao"] and d["nome"] for d in cfg["doencas"].values())
    assert all(i["arquivo"] and i["legenda"] and "referência" in i["legenda"] for i in cfg["imagens"].values())


def test_enviar_foto_referencia_grava_caminho_e_legenda():
    from celeste.orquestrador import app as oapp
    mt, ref = MagicMock(), MagicMock()
    mt.enviar_imagem_link.return_value = "wamid-img"
    n = oapp._enviar_foto(mt, ref, {"contato": "5511999990000"}, "referencia", "doencas_comuns_masculina", "doencas-comuns-masculina.jpg")
    url, legenda = mt.enviar_imagem_link.call_args[0][1], mt.enviar_imagem_link.call_args[0][2]
    assert n == 1 and url.endswith("/imagens-referencia/doencas-comuns-masculina.jpg") and "referência" in legenda
    doc = ref.collection.return_value.document.return_value.set.call_args[0][0]
    assert doc["tipo"] == "image" and doc["imagem"] == "imagens-referencia/doencas-comuns-masculina.jpg" and "imagem de referência" in doc["texto"]


# ------------------------------------------------------------------ saneamento: marcação de ferramenta vazada no texto (caso Curti, 24/10/2026)
_VAZADO = ('E se conseguir ver antes, é só me mandar uma mensagem que já verifico as opções para você. 💛\n\n'
           '<invoke name="atualizar_status">\n<parameter name="status">Vamos retornar na data solicitada</parameter>\n'
           '<parameter name="data_retorno">2026-10-26</parameter>\n</invoke>\n'
           '<invoke name="sinalizar_revisao">\n<parameter name="duvida">Perguntou qual médico fala no vídeo.</parameter>\n</invoke>\n'
           '</function_calls>')


def test_saneamento_extrai_chamadas_e_limpa_texto():
    from celeste.orquestrador import saneamento
    limpo, chamadas = saneamento.extrair_chamadas(_VAZADO, ferramentas_ia.FERRAMENTAS)
    assert limpo == "E se conseguir ver antes, é só me mandar uma mensagem que já verifico as opções para você. 💛"
    assert chamadas == [("atualizar_status", {"status": "Vamos retornar na data solicitada", "data_retorno": "2026-10-26"}),
                        ("sinalizar_revisao", {"duvida": "Perguntou qual médico fala no vídeo."})]
    assert not saneamento.tem_marcacao(limpo) and saneamento.tem_marcacao("ok <function_calls>")
    # texto normal passa intacto; ferramenta inexistente é descartada mas a marcação some; inteiro vira int
    assert saneamento.extrair_chamadas("Oi, tudo bem?\n---\nPosso ajudar?", ferramentas_ia.FERRAMENTAS) == ("Oi, tudo bem?\n---\nPosso ajudar?", [])
    limpo, chamadas = saneamento.extrair_chamadas('Oi <invoke name="nao_existe"><parameter name="x">1</parameter></invoke>', ferramentas_ia.FERRAMENTAS)
    assert (limpo, chamadas) == ("Oi", [])
    _, ch = saneamento.extrair_chamadas('<invoke name="agendar_consulta"><parameter name="id_paciente">6504</parameter></invoke>', ferramentas_ia.FERRAMENTAS)
    assert ch[0][1]["id_paciente"] == 6504 and ch[0][1]["profissional"] == ""


def test_motor_filtra_marcacao_vazada_executa_e_sinaliza():
    cliente = MagicMock()
    cliente.beta.messages.create.return_value = _resp("end_turn", [SimpleNamespace(type="text", text="Imagina, Curti!\n---\n" + _VAZADO)])
    conv = {"id": "c1", "contato": "55", "nome": "Curti"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", conv, [{"role": "user", "content": "oi"}], ctx)
    assert res.baloes == ["Imagina, Curti!", "E se conseguir ver antes, é só me mandar uma mensagem que já verifico as opções para você. 💛"]
    assert res.chamadas == 1   # nenhuma chamada extra ao modelo
    assert [f["nome"] for f in res.ferramentas] == ["atualizar_status", "sinalizar_revisao"] and all(f["vazada"] for f in res.ferramentas)
    assert conv["status"] == "Vamos retornar na data solicitada" and conv["proximo_recontato_em"] == "2026-10-26" and conv["revisar"]


def test_motor_regera_uma_vez_se_sobrou_so_marcacao():
    cliente = MagicMock()
    so_marcacao = '<invoke name="atualizar_status"><parameter name="status">Achou caro</parameter><parameter name="data_retorno"></parameter></invoke>'
    cliente.beta.messages.create.side_effect = [
        _resp("end_turn", [SimpleNamespace(type="text", text=so_marcacao)]),
        _resp("end_turn", [SimpleNamespace(type="text", text="Entendo! Qualquer coisa, me chama.")]),
    ]
    conv = {"id": "c1", "contato": "55", "nome": "Ana"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", conv, [{"role": "user", "content": "caro demais"}], ctx)
    assert res.baloes == ["Entendo! Qualquer coisa, me chama."] and res.chamadas == 2
    assert conv["status"] == "Achou caro" and conv["revisar"]
    assert "[sistema]" in cliente.beta.messages.create.call_args.kwargs["messages"][-1]["content"]


def test_motor_filtra_relatorio_interno_depois_da_ferramenta():
    """30/11/2026 (final 6775): depois de atualizar_status o modelo escreveu um relatório do que fez e ele saiu no WhatsApp."""
    from celeste.orquestrador import saneamento
    relatorio = ('Respondi ao lead com uma despedida educada, sem insistir, e marquei a conversa como "Irá nos retornar", sem data de retorno.\n\n'
                 '- **O que ele disse:** recusou a consulta porque mora na Baixada.\n- **Por que esse status:** ele não pediu data.')
    cliente = MagicMock()
    cliente.beta.messages.create.side_effect = [
        _resp("tool_use", [SimpleNamespace(type="text", text="Imagina, não precisa se desculpar!\n---\nFico à disposição! 💛"),
                           SimpleNamespace(type="tool_use", id="t1", name="atualizar_status", input={"status": "Irá nos retornar", "data_retorno": ""})]),
        _resp("end_turn", [SimpleNamespace(type="text", text=relatorio)]),
    ]
    conv = {"id": "c1", "contato": "55", "nome": "Oi"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", conv, [{"role": "user", "content": "Sou da baixada e sem tempo"}], ctx)
    assert res.baloes == ["Imagina, não precisa se desculpar!", "Fico à disposição! 💛"]
    assert any(f["nome"] == "filtro_relatorio_interno" for f in res.ferramentas) and conv["status"] == "Irá nos retornar"
    # mensagens normais da Celeste passam (varredura das 1.923 mensagens enviadas até 30/11: só o caso real foi pego)
    for ok in ("Qual o status do seu tratamento hoje?", "Sua consulta está confirmada para terça às 15h.", "*Endereço:* Rua Tabapuã",
               "Muitos pacientes nossos não moram na capital."):
        assert not saneamento.e_relatorio_interno(ok), ok


def test_confirmar_presenca_simulado_envia_texto_e_video(monkeypatch):
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp, "_cfg_atendimento", lambda: {"modo": "teste", "numeros_teste": ["5511900000001"], "numeros_teste_escrita_real": []})
    ref, mt = MagicMock(), MagicMock()
    mt.enviar_texto.return_value = "wamid.txt"; mt.enviar_video_link.return_value = "wamid.vid"
    conv = {"id": "c1", "contato": "5511900000001", "nome": "Ana Souza", "teste": True, "id_agendamento_tisaude": 123,
            "agendamento": {"data": "2026-10-29", "hora": "14:00", "profissional": "dra_luciana"}}
    r = oapp._responder_confirmar_presenca(ref, conv, mt)
    assert r["fluxo"] == "consulta_confirmar" and r["tisaude"] == "simulado" and r["enviado"] == 2
    texto = mt.enviar_texto.call_args.args[1]
    assert "Presença confirmada" in texto and "quinta-feira, 29/10" in texto and "14h" in texto and texto.startswith("Perfeito, Ana!")
    assert "confirmou_dra_luciana" in mt.enviar_video_link.call_args.args[1]
    campos = ref.set.call_args.args[0]
    assert campos["agendamento"]["status"] == "Confirmado" and campos["rotinas_consulta"]["confirmado_no_tisaude"] and not campos.get("revisar")



# ------------------------------------------------------------------ portão antes do envio (26/10/2026)
def _juiz(aprovado, motivo=""):
    txt = '{"aprovado": true}' if aprovado else '{"aprovado": false, "motivo": "%s"}' % motivo
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=txt)], usage=_uso(input_tokens=4000, output_tokens=20))


def test_portao_gatilhos_e_parse():
    from celeste.orquestrador import portao
    assert portao.arriscada(["Com a Dra. Luciana, na sexta, 16/10, tenho às 13h."]) and portao.arriscada(["A consulta é R$ 1.200,00."])
    assert portao.arriscada(["Tem desconto para indicação?"]) and not portao.arriscada(["Oi, Ana! Tudo bem? Posso te ajudar com mais alguma coisa?"])
    assert portao._parse('{"aprovado": false, "motivo": "valor errado"}') == (False, "valor errado")
    assert portao._parse("blá {\"aprovado\": true} blá") == (True, "") and portao._parse("sem json") is None
    cliente = MagicMock(); cliente.messages.create.side_effect = RuntimeError("api fora")
    ok, motivo, uso = portao.avaliar(cliente, [{"role": "user", "content": "oi"}], ["R$ 10"], [])
    assert ok and uso is None and "indispon" in motivo


def test_motor_portao_reprova_regera_e_aprova(monkeypatch):
    monkeypatch.setattr(motor.portao, "ativo", lambda: True)   # o portão está desligado no YAML (26/10); o teste liga só aqui
    cliente = MagicMock()
    cliente.beta.messages.create.side_effect = [
        _resp("end_turn", [SimpleNamespace(type="text", text="A consulta com a Dra. custa R$ 500,00.")]),
        _resp("end_turn", [SimpleNamespace(type="text", text="A consulta com a Dra. Luciana Passoni é R$ 1.200,00.")]),
    ]
    cliente.messages.create.side_effect = [_juiz(False, "valor da consulta errado; na base é R$ 1.200,00"), _juiz(True)]
    conv = {"id": "c1", "contato": "55", "nome": "Ana"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", conv, [{"role": "user", "content": "quanto custa?"}], ctx)
    assert res.baloes == ["A consulta com a Dra. Luciana Passoni é R$ 1.200,00."] and res.chamadas == 2
    portoes = [f for f in res.ferramentas if f["nome"] == "portao"]
    assert len(portoes) == 2 and portoes[0]["erro"] and not portoes[1]["erro"]
    assert "[sistema] O revisor interno reprovou" in cliente.beta.messages.create.call_args.kwargs["messages"][-1]["content"]
    assert res.tokens["input_tokens"] == 2 * 1000 + 2 * 4000 and not conv.get("revisar")


def test_motor_portao_reprova_duas_vezes_manda_fallback(monkeypatch):
    monkeypatch.setattr(motor.portao, "ativo", lambda: True)   # o portão está desligado no YAML (26/10); o teste liga só aqui
    cliente = MagicMock()
    cliente.beta.messages.create.side_effect = [
        _resp("end_turn", [SimpleNamespace(type="text", text="Atendemos aos sábados às 9h.")]),
        _resp("end_turn", [SimpleNamespace(type="text", text="Aos sábados temos vaga às 10h.")]),
    ]
    cliente.messages.create.side_effect = [_juiz(False, "não atende sábado"), _juiz(False, "não atende sábado")]
    conv = {"id": "c1", "contato": "55", "nome": "Ana"}
    ctx = _ctx(conv); ctx.atualizar = lambda campos: conv.update(campos)
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", conv, [{"role": "user", "content": "atende sábado?"}], ctx)
    assert res.baloes == [config.parametros()["portao"]["fallback"]] and conv.get("revisar")
    assert [f["nome"] for f in res.ferramentas] == ["portao", "portao", "sinalizar_revisao"]


def test_motor_portao_nao_revisa_resposta_sem_risco():
    cliente = MagicMock()
    cliente.beta.messages.create.return_value = _resp("end_turn", [SimpleNamespace(type="text", text="Oi, Ana! Tudo bem? Posso te ajudar com mais alguma coisa?")])
    conv = {"id": "c1", "contato": "55", "nome": "Ana"}
    res = motor.Motor(cliente=cliente).responder("leads_perdidos", conv, [{"role": "user", "content": "oi"}], _ctx(conv))
    assert res.baloes and not cliente.messages.create.called


def test_portao_contexto_ignora_reprovacao_anterior():
    from celeste.orquestrador import portao
    msgs = [{"role": "user", "content": "tem desconto?"},
            {"role": "assistant", "content": [{"type": "text", "text": "Temos condições especiais!"}]},
            {"role": "user", "content": "[sistema] O revisor interno reprovou a sua resposta: promete condições especiais. Reescreva."}]
    ctx = portao.contexto_recente(msgs)
    assert ctx == "LEAD: tem desconto?" and "[sistema]" not in ctx and "condições especiais" not in ctx



def test_espelhar_lead_cria_fila_para_numero_de_teste(monkeypatch):
    from celeste.orquestrador import app as oapp
    monkeypatch.setattr(oapp, "_cfg_atendimento", lambda: {"modo": "teste", "numeros_teste": ["5511900000001"]})
    ref = MagicMock(); ref.get.return_value.exists = False
    db = MagicMock(); db.collection.return_value.document.return_value = ref
    monkeypatch.setattr(oapp, "db", db)
    oapp._espelhar_lead({"id": "c1", "contato": "5511900000001", "nome": "Ana Souza", "status": "Vamos retornar na data solicitada", "proximo_recontato_em": "2026-10-27T11:30"})
    dados = ref.set.call_args.args[0]
    assert dados["teste"] and dados["elegivel"] and dados["passo"] == 1 and dados["primeiro_nome"] == "Ana"
    assert dados["status_ia"] == "Vamos retornar na data solicitada" and dados["proximo_recontato_em"] == "2026-10-27T11:30"
    ref.get.return_value.exists = True; ref.set.reset_mock()
    oapp._espelhar_lead({"id": "c1", "contato": "5511900000001", "status": "Em conversa"})
    assert "teste" not in ref.set.call_args.args[0]   # lead existente: só atualiza


def test_historico_conversa_que_comeca_com_template(monkeypatch):
    # 27/10/2026: lead tocou "Quero continuar" no T1 e a Celeste não respondeu (AttributeError no 1º turno, que já é string)
    from datetime import datetime, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as orq
    msgs = [SimpleNamespace(id="w1", to_dict=lambda: {"direcao": "template", "tipo": "template", "texto": "Olá, Carlos! Aqui é a Celeste",
                                                       "recebido_em": datetime(2026, 10, 27, 22, 12, tzinfo=timezone.utc)}),
            SimpleNamespace(id="w2", to_dict=lambda: {"direcao": "lead", "tipo": "button", "texto": "Quero continuar",
                                                       "recebido_em": datetime(2026, 10, 27, 22, 13, tzinfo=timezone.utc)})]
    col = MagicMock(); col.order_by.return_value.stream.return_value = msgs
    ref = MagicMock(); ref.collection.return_value = col
    turnos, ultimo = orq._historico(ref, MagicMock())
    assert [t["role"] for t in turnos] == ["user", "assistant", "user"]
    assert isinstance(turnos[0]["content"], str) and "Quero continuar" in turnos[2]["content"] and ultimo == "w2"


def test_midia_so_marcada_depois_do_envio_real():
    # 28/10/2026: resposta descartada (lead mandou outra mensagem) deixava o vídeo marcado como enviado sem ter saído
    from celeste.orquestrador import app as oapp
    gravados = []
    ref = SimpleNamespace(set=lambda campos, merge=False: gravados.append(campos))
    conv = {"videos_enviados": []}
    oapp._atualizar_conversa(ref, conv, {"videos_enviados": ["tecnologias"], "status": "Em conversa"})
    assert conv["videos_enviados"] == ["tecnologias"]   # a mesma resposta não manda duas vezes
    assert gravados == [{"status": "Em conversa"}]       # mas nada de mídia vai ao Firestore antes do envio
    oapp._atualizar_conversa(ref, conv, {"fotos_enviadas": ["x.jpg"]})
    assert gravados == [{"status": "Em conversa"}]


def test_nome_informado_pelo_lead_vale_nas_mensagens_fixas(monkeypatch):
    # 28/10/2026: cadastro "ECOLIFE INTERNATIONAL"; o lead disse "Valter" e a mensagem do "Agora não" saiu "Entendo, Ecolife!"
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as oapp
    ctx = _ctx({"id": "c1", "frente": "leads_perdidos", "nome": "ECOLIFE INTERNATIONAL"})
    ctx.atualizar = ctx.conversa.update
    saida, erro = ferramentas_ia.executar("registrar_nome", {"nome": "  Valter "}, ctx)
    assert not erro and ctx.conversa["nome_tratamento"] == "Valter"
    assert oapp.primeiro_nome_conversa(ctx.conversa) == "Valter"
    assert oapp.primeiro_nome_conversa({"nome": "ana souza"}) == "Ana" and oapp.primeiro_nome_conversa({}) == ""
    assert "Como chamar o lead: Valter" in prompt.contexto_lead(ctx.conversa)


def test_celeste_responde_para_o_numero_que_a_meta_usa():
    from celeste.orquestrador import app as oapp
    assert oapp.destino({"contato": "5562985767814", "wa_id": "556285767814"}) == "556285767814"   # Steffany (03/11/2026)
    assert oapp.destino({"contato": "5562985767814", "wa_id": None}) == "5562985767814"
    assert oapp.destino({"contato": "5511999990000"}) == "5511999990000"


def test_cortesia_solta_apos_opt_out():
    from celeste.orquestrador import abertura as ab
    assert ab.e_agradecimento_solto("Obrigada") and ab.e_agradecimento_solto("Obrigada! 🙏") and ab.e_agradecimento_solto("valeu")
    assert ab.e_cortesia_solta("Obrigada") and ab.e_cortesia_solta("ok") and ab.e_cortesia_solta("Beleza, tchau") is False   # 2 fechamentos juntos: não está na lista
    assert ab.e_cortesia_solta("👍") and ab.e_cortesia_solta("❤️") and ab.e_cortesia_solta("Tudo bem")
    assert not ab.e_cortesia_solta("Obrigada, mas quanto custa a consulta?")
    assert not ab.e_cortesia_solta("Quero agendar") and not ab.e_cortesia_solta("") and not ab.e_agradecimento_solto("ok")


def test_status_apos_template_estao_na_lista_de_status():
    from celeste.comum import config
    p = config.parametros()
    lista = set(p["leads_perdidos"]["status_ia"])
    assert set(p["disparos"]["status_apos_template"].values()) <= lista
    assert p["disparos"]["status_apos_template"]["T4"] == "Template enviado (3°)"   # 03/11/2026: era "(1°)"
    assert "Template enviado (3°)" in p["leads_perdidos"]["recontato_por_status_ia"]
    import inspect
    from celeste.jobs import disparos
    assert inspect.getsource(disparos.decidir).count("Template enviado (3°)") == 1
    assert inspect.getsource(disparos._completar_resposta_e_entrega).count("Template enviado (3°)") == 1
    assert p["t1_botoes"]["cortesia_agradecimento_texto"].startswith("De nada") and p["ia"]["reabrir_conversa_fechada_horas"] == 24


def test_buscar_horarios_filtra_dia_da_semana_e_hora():
    """04/11/2026 (lead que só podia sexta às 17h): a ferramenta devolve as próximas sextas 17h, olhando 60 dias,
    em vez dos 2 primeiros horários do dia (que faziam a Celeste dizer 'às 17h não tem')."""
    ts = MagicMock()
    ts.buscar_horarios.return_value = [{"data": "2026-11-13", "hora": "11:00"}, {"data": "2026-11-13", "hora": "15:00"}, {"data": "2026-11-13", "hora": "17:00"},
                                       {"data": "2026-11-16", "hora": "17:00"}, {"data": "2026-11-27", "hora": "17:00"}, {"data": "2026-12-04", "hora": "17:00"}]
    conv = {"id": "c1", "frente": "leads_perdidos"}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dr_lucas", "a_partir_de": "", "dias": 14, "dia_semana": "sexta", "hora": "17h"}, ctx)
    assert not erro
    r = json.loads(saida)
    assert [(h["data"], h["hora"]) for h in r["livres"]] == [("2026-11-13", "17:00"), ("2026-11-27", "17:00")]
    assert r["pedido_sem_vaga"] is False and r["pedido"] == {"dia_semana": "sexta", "hora": "17:00"}
    assert ts.buscar_horarios.call_args.kwargs["dias"] >= 60
    assert "2026-11-27 17:00" in conv["horarios_oferecidos"]
    # nenhum horário atende: avisa e cai nos mais próximos
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dr_lucas", "a_partir_de": "", "dias": 14, "dia_semana": "sabado", "hora": ""}, ctx)
    r = json.loads(saida)
    assert r["pedido_sem_vaga"] is True and r["livres"][0]["data"] == "2026-11-13" and "NÃO há sabado" in r["aviso"]
    assert ferramentas_ia.normalizar_hora("17") == "17:00" and ferramentas_ia.normalizar_hora("17h30") == "17:30" and ferramentas_ia.normalizar_hora("tarde") == ""


def test_buscar_horarios_prioridade_dra_luciana_depois_dr_lucas():
    """04/11/2026 (lead disse 'sexta-feira' sem escolher médico; a Celeste perguntou 'prefere a Dra. ou o Dr.?' e ofereceu terça):
    com profissional='prioridade' a ferramenta olha a Dra. Luciana no dia pedido, o Dr. Lucas só no dia em que ela não tem vaga,
    e completa as 2 opções com a sexta seguinte quando a primeira rende uma só."""
    agenda = {"dra_luciana": [{"data": "2026-11-10", "hora": "13:00"}, {"data": "2026-11-20", "hora": "17:00"}, {"data": "2026-11-27", "hora": "13:00"}, {"data": "2026-11-27", "hora": "17:00"}],
              "dr_lucas": [{"data": "2026-11-13", "hora": "11:00"}, {"data": "2026-11-13", "hora": "15:00"}, {"data": "2026-11-20", "hora": "11:00"}]}
    ts = MagicMock()
    ts.buscar_horarios.side_effect = lambda prof, dias=None, a_partir_de=None: [h for h in agenda[prof] if not a_partir_de or h["data"] >= a_partir_de.isoformat()]
    ts.agendar_consulta.return_value = {"id": 7, "status": 0}
    conv = {"id": "c1", "frente": "leads_perdidos"}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "prioridade", "a_partir_de": "", "dias": 14, "dia_semana": "sexta", "hora": ""}, ctx)
    assert not erro
    r = json.loads(saida)
    # sexta 13/11: a Dra. Luciana não tem vaga → os 2 do Dr. Lucas; só sextas (a terça 10/11 da Dra. Luciana nunca entra)
    assert [(h["data"], h["hora"], h["profissional"]) for h in r["livres"]] == [("2026-11-13", "11:00", "dr_lucas"), ("2026-11-13", "15:00", "dr_lucas")]
    assert r["profissionais_oferecidos"] == ["dr_lucas"] and "Dra. Luciana não tem vaga" in r["aviso"] and r["pedido_sem_vaga"] is False
    assert {c.args[0] for c in ts.buscar_horarios.call_args_list} == {"dra_luciana", "dr_lucas"}
    assert conv["horarios_oferecidos_prof"]["2026-11-13 15:00"] == "dr_lucas"
    # agendar um horário do Dr. Lucas com a Dra. Luciana é recusado; com o profissional certo, passa
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 1, "profissional": "dra_luciana", "data": "2026-11-13", "hora": "15:00"}, ctx)
    assert erro and "dr_lucas" in saida
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 1, "profissional": "dr_lucas", "data": "2026-11-13", "hora": "15:00"}, ctx)
    assert not erro
    # a partir de 16/11: sexta 20/11 a Dra. Luciana tem 1 (17h) → ela, e não o Dr. Lucas; completa com a sexta seguinte, de novo ela primeiro
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "prioridade", "a_partir_de": "2026-11-16", "dias": 14, "dia_semana": "sexta", "hora": ""}, ctx)
    r = json.loads(saida)
    assert [(h["data"], h["hora"], h["profissional"]) for h in r["livres"]] == [("2026-11-20", "17:00", "dra_luciana"), ("2026-11-27", "13:00", "dra_luciana")]
    # sem dia da semana: dia a dia a partir de 09/11, Dra. Luciana primeiro (terça 10/11), depois o dia seguinte com vaga (sexta 13/11, Dr. Lucas)
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "prioridade", "a_partir_de": "2026-11-09", "dias": 14, "dia_semana": "", "hora": ""}, ctx)
    r = json.loads(saida)
    assert [(h["data"], h["profissional"]) for h in r["livres"]] == [("2026-11-10", "dra_luciana"), ("2026-11-13", "dr_lucas")]
    assert r["profissionais_oferecidos"] == ["dra_luciana", "dr_lucas"] and "profissionais diferentes" in r["aviso"]
    # médico escolhido pelo lead: só ele
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dra_luciana", "a_partir_de": "", "dias": 14, "dia_semana": "sexta", "hora": ""}, ctx)
    assert {h["profissional"] for h in json.loads(saida)["livres"]} == {"dra_luciana"}
    # sábado: ninguém atende → pedido_sem_vaga e os mais próximos, com a prioridade
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "prioridade", "a_partir_de": "", "dias": 14, "dia_semana": "sabado", "hora": ""}, ctx)
    r = json.loads(saida)
    assert r["pedido_sem_vaga"] is True and r["livres"][0]["data"] == "2026-11-10" and r["livres"][0]["profissional"] == "dra_luciana"


def test_lembrete_depois_do_video_pergunta_se_conseguiu_assistir():
    """05/11/2026 (clínica): retomada de quem tocou 'Quero ver o vídeo' e sumiu: texto fixo novo, com a pergunta de diagnóstico."""
    from celeste.orquestrador import lembretes_texto as lt
    conv = {"nome": "Ana Souza", "ultima": {"direcao": "celeste", "texto": "Assista com calma e depois me conta o que achou! 😊"}}
    assert lt.etapa(conv) == "video"
    t1 = lt.texto_lembrete(conv, 1)
    assert t1.startswith("Oi, Ana! Conseguiu assistir ao vídeo da Dra. Luciana? 💛") and "diagnóstico" in t1 and ":" not in t1
    t2 = lt.texto_lembrete(conv, 2)   # 10/11/2026 (clínica): envolve, pergunta do caso
    assert t2.startswith("Ana, me conta um pouquinho do seu caso?") and "tratamento" in t2 and ":" not in t2
    # 10/11/2026: depois do lembrete 1 a última mensagem é o próprio lembrete; a etapa vem de `lembrete_etapa` (caso Claudia, 07/11)
    depois = {"nome": "Ana Souza", "lembretes_enviados": 1, "lembrete_etapa": "video", "ultima": {"direcao": "celeste", "texto": lt.texto_lembrete(conv, 1)}}
    assert lt.etapa(depois) == "video" and lt.texto_lembrete(depois, 2) == t2
    assert lt.etapa(dict(depois, lembretes_enviados=0)) == "geral"   # o lead respondeu (o gateway zera o contador): a etapa volta a ser lida da última mensagem
    sem_nome = lt.texto_lembrete({"nome": "", "ultima": conv["ultima"]}, 1)
    assert sem_nome.startswith("Oi! Conseguiu assistir") and "{nome}" not in sem_nome


def test_despedida_e_reacao_ficam_sem_resposta(monkeypatch):
    # 13/11/2026 (caso Andrea): consulta marcada, a Celeste escreveu "Até breve", a paciente mandou "Boa tarde 🙏😊" e recebeu
    # "Boa tarde, Andrea! Tudo bem? 😊". Duas reações com emoji também viraram balões.
    from datetime import datetime, timedelta, timezone
    from celeste.ferramentas import meta
    from celeste.orquestrador import silencio
    t0 = datetime(2026, 11, 13, 20, 1, 0, tzinfo=timezone.utc)

    def c(texto, seg=0, wid="c1", direcao="celeste", tipo="text"):
        return {"id": wid, "direcao": direcao, "tipo": tipo, "texto": texto, "recebido_em": t0 + timedelta(seconds=seg)}

    def l(texto, seg=3, tipo="text", alvo=None):
        return {"id": f"l{seg}", "direcao": "lead", "tipo": tipo, "texto": texto, "contexto_wamid": alvo, "recebido_em": t0 + timedelta(seconds=seg)}

    ate_breve = c("Obrigada pela compreensão, Andrea! Até breve 💙")
    assert silencio.motivo([l("Magina sem problemas até", -10), ate_breve, l("Boa tarde 🙏🏽☺️")])            # o caso real
    assert silencio.motivo([c("Poxa, desculpe pelo transtorno! Obrigada pela paciência e até segunda, 30/11 💙"), l("Magina sem problemas até")])
    assert silencio.motivo([ate_breve, l("Mas ok tudo bem obrigada 🙏🏽")]) and silencio.motivo([ate_breve, l("🙏🏽")])
    assert silencio.motivo([ate_breve, l("Boa tarde", 3 * 3600)]) is None                                    # horas depois: está voltando
    assert silencio.motivo([ate_breve, l("Obrigada", 3 * 3600)])                                             # agradecimento não tem prazo
    assert silencio.motivo([ate_breve, l("Boa tarde, qual o endereço de vocês?")]) is None                   # tem assunto
    assert silencio.motivo([ate_breve, l("Ainda está sem áudio"), l("Mas ok tudo bem obrigada", 8)]) is None
    assert silencio.motivo([c("Qual dia da semana fica melhor para você?"), l("Boa tarde")]) is None          # pergunta em aberto
    assert silencio.motivo([c("A consulta é paga no dia, em cartão, pix ou dinheiro."), l("Ok obrigada")]) is None   # a Celeste não se despediu
    assert silencio.motivo([c("Olá, Ana. Vamos encerrar a sua solicitação.", direcao="template", tipo="template"), l("Obrigada")]) is None
    assert silencio.motivo([ate_breve, l("Sim, tenho interesse", tipo="button")]) is None

    # reações
    dados = c("Por gentileza, poderia me informar os dados abaixo para reservar o horário?", wid="q1")
    info = c("Sua consulta ficou marcada para segunda, 30/11, às 11h, com o Dr. Lucas Vieira.", wid="i1")
    assert silencio.motivo([info, l("🙏", tipo="reaction", alvo="i1")]) == "reação a mensagem que não era pergunta"
    assert silencio.motivo([dados, info, l("👍", tipo="reaction", alvo="q1")]) is None                         # pode ser a resposta: modelo decide
    assert silencio.motivo([dados, l("👍", tipo="reaction", alvo="fora-da-janela")]) is None                   # alvo desconhecido: vale o último balão
    assert silencio.motivo([info, l("", tipo="reaction", alvo="i1")]) == "reação removida"
    assert silencio.motivo([c("Quer que a gente avalie?", direcao="template", tipo="template", wid="t1"), l("👍", tipo="reaction", alvo="t1")]) is None

    # marca que o modelo escreve quando decide não responder
    for marca in ("[sem resposta]", "[sem_resposta]", " [Sem resposta]. ", "sem resposta"):
        assert silencio.MARCA_SEM_RESPOSTA.match(marca)
    assert not silencio.MARCA_SEM_RESPOSTA.match("Fiquei sem resposta do sistema, Ana.")
    regras = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8") if hasattr(config, "RAIZ") else open("prompts/leads-perdidos-v0.md", encoding="utf-8").read()
    assert regras.count("`[sem resposta]`") >= 2 and "Reação com emoji não é mensagem" in regras

    # webhook da Meta: a reação chega com o emoji e a mensagem reagida
    ev = meta.normalizar_webhook({"entry": [{"changes": [{"value": {"contacts": [{"wa_id": "5511900000001", "profile": {"name": "Ana"}}], "messages": [
        {"id": "wr", "from": "5511900000001", "timestamp": "1", "type": "reaction", "reaction": {"message_id": "i1", "emoji": "🙏"}}]}}]}]})[0]
    assert ev["tipo"] == "reaction" and ev["texto"] == "🙏" and ev["contexto"] == "i1"

    # histórico: a reação diz o emoji e a mensagem; reação sem emoji não entra
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as orq
    docs = [SimpleNamespace(id="q1", to_dict=lambda: {"direcao": "celeste", "tipo": "text", "texto": "Posso reservar para você?", "recebido_em": t0}),
            SimpleNamespace(id="r0", to_dict=lambda: {"direcao": "lead", "tipo": "reaction", "texto": None, "recebido_em": t0}),
            SimpleNamespace(id="r1", to_dict=lambda: {"direcao": "lead", "tipo": "reaction", "texto": "👍", "contexto_wamid": "q1", "recebido_em": t0})]
    col = MagicMock(); col.order_by.return_value.stream.return_value = docs
    ref = MagicMock(); ref.collection.return_value = col
    turnos, ultimo = orq._historico(ref, MagicMock())
    assert turnos[-1]["role"] == "user" and turnos[-1]["content"] == '[o lead reagiu com 👍 à sua mensagem "Posso reservar para você?"]' and ultimo == "r1"
    col.order_by.return_value.stream.return_value = docs[:2]
    turnos, _ = orq._historico(ref, MagicMock())
    assert turnos[-1]["role"] == "assistant"   # só a reação removida: nada novo do lead


def test_prompt_ritmo_depois_do_nao_tenho_diagnostico():
    # 13/11/2026 (conversa de teste): depois de "Boa noite" e "Não" (sem diagnóstico) a Celeste pediu o dia, repetiu a pergunta
    # dois minutos depois, atribuiu a consulta à Dra. Luciana sem a lead escolher e reescreveu o texto de valor em dois balões.
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    assert 'Depois de "não tenho diagnóstico" vem uma pergunta sobre o caso, não a agenda' in pr
    assert "A pergunta do dia é feita uma vez só" in pr
    assert "Esse texto sai palavra por palavra e em um balão só" in pr
    assert "Resposta de uma palavra só do lead" in pr and "não atribua a consulta a um dos dois" in pr
    regras = pr.split("\n")
    i_diag = next(i for i, l in enumerate(regras) if l.startswith('- **Depois de "não tenho diagnóstico"'))
    i_saud = next(i for i, l in enumerate(regras) if l.startswith("- **Lead que volta só com uma saudação"))
    i_agenda = next(i for i, l in enumerate(regras) if l.startswith("- **Pedido de agenda pendente não se repete"))
    assert i_diag < i_saud < i_agenda   # as referências "acima"/"abaixo" entre as regras dependem desta ordem


def test_prompt_lead_em_outra_clinica_so_agradece_e_encerra():
    # 15/11/2026 (caso real): "Já estou fazendo" recebeu apresentação + oferta, depois o lembrete "Aguardo seu retorno!" e, ao dizer
    # que já tinha feito o transplante, um argumento clínico. Decisão da clínica (16/11/2026): só agradecer e encerrar.
    from celeste.jobs import lembretes
    from celeste.orquestrador import ferramentas_ia
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("- **Lead que já trata em outro lugar ou já fez o tratamento: só agradeça e encerre"))
    assert "um balão só, de agradecimento" in regra and '`atualizar_status` com "Está em outra clínica"' in regra
    assert "`[sem resposta]`" in regra and "Não confunda com quem continua interessado" in regra
    assert "Está em outra clínica" in lembretes.STATUS_FINAIS
    ok, motivo = lembretes.elegivel({"frente": "leads_perdidos", "aberta": True, "status": "Está em outra clínica"}, None)
    assert not ok and "Está em outra clínica" in motivo
    desc = next(f for f in ferramentas_ia.FERRAMENTAS if f["name"] == "atualizar_status")["description"]
    assert "Está em outra clínica" in desc


def test_mensagem_que_chega_durante_o_envio_nao_fica_sem_resposta(monkeypatch):
    # 13/11/2026 (caso Mí): "Sim" às 16:04:02; a resposta saiu às 16:04:15,2 e no mesmo segundo chegou "Estou resolvendo um in no
    # trabalho" (horário da Meta 16:04:15,0). Na ordem ela ficou antes da resposta, o histórico terminou na Celeste e ninguém respondeu.
    from datetime import datetime, timedelta, timezone
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "Client", MagicMock())
    from celeste.orquestrador import app as orq
    t0 = datetime(2026, 11, 13, 16, 4, 0, tzinfo=timezone.utc)

    def m(wid, direcao, rec, grav, lido=None):
        d = {"id": wid, "direcao": direcao, "tipo": "text", "texto": wid, "recebido_em": t0 + timedelta(seconds=rec), "gravado_em": t0 + timedelta(seconds=grav)}
        if lido is not None:
            d["lido_em"] = t0 + timedelta(seconds=lido)
        return d

    sim, resposta = m("sim", "lead", 2, 3), m("resposta", "celeste", 15.2, 15.2, lido=6)
    no_trabalho = m("trabalho", "lead", 15.0, 16.2)
    assert [x["id"] for x in orq._nao_lidas([sim, no_trabalho, resposta])] == ["trabalho"]          # o caso real
    assert orq._nao_lidas([sim, resposta]) == []                                                     # conversa normal
    b1, b2 = m("b1", "celeste", 15, 15, lido=6), m("b2", "celeste", 18, 18, lido=6)
    entre = m("entre", "lead", 16, 16.5)
    assert [x["id"] for x in orq._nao_lidas([sim, b1, entre, b2])] == ["entre"]                      # chegou entre dois balões
    depois = m("r2", "celeste", 30, 30, lido=20)
    assert orq._nao_lidas([sim, b1, entre, b2, depois]) == []                                        # outra resposta já leu
    lembrete = {"id": "l", "direcao": "celeste", "tipo": "text", "modelo": "script", "recebido_em": t0 + timedelta(hours=3), "gravado_em": t0 + timedelta(hours=3)}
    assert [x["id"] for x in orq._nao_lidas([sim, b1, entre, b2, lembrete])] == ["entre"]            # lembrete depois não conta como leitura
    assert orq._nao_lidas([sim, m("antigo", "celeste", 15, 15), no_trabalho]) == []                  # balão sem carimbo (antes de 13/11) e mensagem no fim

    # reposiciona depois da última mensagem, guardando o horário original
    gravados = {}
    ref = MagicMock(); ref.id = "c1"
    ref.collection.return_value.document.side_effect = lambda wid: SimpleNamespace(set=lambda campos, merge=False: gravados.__setitem__(wid, campos))
    monkeypatch.setattr(orq, "_ultimas_mensagens", lambda r, quantas=15: [sim, no_trabalho, resposta])
    assert orq._reposicionar_nao_lidas(ref) is True
    assert gravados["trabalho"]["recebido_em"] > resposta["recebido_em"] and gravados["trabalho"]["recebido_em_meta"] == no_trabalho["recebido_em"]
    monkeypatch.setattr(orq, "_ultimas_mensagens", lambda r, quantas=15: [sim, resposta])
    assert orq._reposicionar_nao_lidas(ref) is False


def test_consulta_cancelada_pela_clinica_oferece_3_horarios_e_remarca():
    # 17/11/2026 (caso real): a recepção desmarcou, a pedido da médica, uma consulta agendada pela Celeste. Decisão da clínica: template
    # de cancelamento, pedido de desculpas e os 3 horários mais próximos do mesmo profissional (fora disso continuam 2).
    import json
    livres = [{"data": "2026-11-18", "hora": "16:00"}, {"data": "2026-11-23", "hora": "14:00"}, {"data": "2026-11-23", "hora": "15:00"},
              {"data": "2026-11-24", "hora": "12:00"}]
    ts = MagicMock(); ts.buscar_horarios.return_value = livres
    ts.reagendar.return_value = {"data": "2026-11-23", "hora": "14:00:00"}
    conv = {"id": "c1", "frente": "leads_perdidos", "status": "Agendado", "id_agendamento_tisaude": 47,
            "agendamento": {"profissional": "dra_luciana", "data": "2026-11-17", "hora": "14:00", "status": "Desmarcado"},
            "cancelada_pela_clinica": {"data": "2026-11-17", "hora": "14:00", "profissional": "dra_luciana"}}
    ctx = _ctx(conv, ts=ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dra_luciana", "a_partir_de": "", "dias": 14}, ctx)
    d = json.loads(saida)
    assert not erro and [(l["data"], l["hora"]) for l in d["livres"]] == [("2026-11-18", "16:00"), ("2026-11-23", "14:00"), ("2026-11-23", "15:00")]
    assert "cancelada PELA CLÍNICA" in d["aviso"] and "desculpas" in d["aviso"]
    saida, erro = ferramentas_ia.executar("reagendar", {"id_agendamento": 47, "data": "2026-11-23", "hora": "14:00"}, ctx)
    assert not erro and conv["cancelada_pela_clinica"] is None and conv["agendamento"]["data"] == "2026-11-23" and conv["rotinas_consulta"] == {}
    saida, erro = ferramentas_ia.executar("buscar_horarios", {"profissional": "dra_luciana", "a_partir_de": "", "dias": 14}, ctx)
    assert len(json.loads(saida)["livres"]) == 2   # remarcou: volta ao normal
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("- **Consulta cancelada pela clínica (decisão da clínica, 17/11/2026"))
    assert "peça desculpas pelo transtorno em uma frase" in regra and "os 3 horários que a ferramenta devolver" in regra and "`reagendar`" in regra


def test_agendar_horario_ja_do_proprio_lead_confirma_em_vez_de_recusar():
    # 18/11/2026 (caso real): dados do lead + "qual o valor?" segundos depois. A 1ª resposta agendou e foi descartada; a 2ª recebeu
    # "horário acabou de ser ocupado" (pelo próprio lead) e disse que a vaga tinha sido tomada.
    import json
    ts = MagicMock()
    ts.agenda.return_value = [{"id": "77", "hora": "12:00:00", "idPcte": "6741", "status": "0"}, {"id": "78", "hora": "16:00:00", "idPcte": "1", "status": "0"}]
    conv = {"id": "c1", "frente": "leads_perdidos", "horarios_oferecidos": ["2026-12-03 12:00"]}
    ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 6741, "profissional": "dra_luciana", "data": "2026-12-03", "hora": "12:00"}, ctx)
    d = json.loads(saida)
    assert not erro and d["id_agendamento"] == 77 and "já estava marcada" in d["aviso"] and conv["status"] == "Agendado"
    ts.agendar_consulta.assert_not_called()
    # corrida: as duas respostas conferem antes de qualquer uma gravar; a 2ª recebe "ocupado" e confere de novo
    ts2 = MagicMock()
    ts2.agenda.side_effect = [[], [{"id": "77", "hora": "12:00:00", "idPcte": "6741", "status": "0"}]]
    ts2.agendar_consulta.side_effect = RuntimeError("horário acabou de ser ocupado")
    conv2 = {"id": "c2", "frente": "leads_perdidos", "horarios_oferecidos": ["2026-12-03 12:00"]}
    ctx2 = _ctx(conv2, ts2); ctx2.atualizar = lambda campos: conv2.update(campos)
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 6741, "profissional": "dra_luciana", "data": "2026-12-03", "hora": "12:00"}, ctx2)
    assert not erro and json.loads(saida)["id_agendamento"] == 77
    # ocupado por OUTRA pessoa continua sendo erro
    ts3 = MagicMock(); ts3.agenda.return_value = [{"id": "78", "hora": "12:00:00", "idPcte": "1", "status": "0"}]
    ts3.agendar_consulta.side_effect = RuntimeError("horário acabou de ser ocupado")
    conv3 = {"id": "c3", "frente": "leads_perdidos", "horarios_oferecidos": ["2026-12-03 12:00"]}
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 6741, "profissional": "dra_luciana", "data": "2026-12-03", "hora": "12:00"}, _ctx(conv3, ts3))
    assert erro and "ocupado" in saida


def test_agendar_nao_cria_segunda_consulta_do_mesmo_paciente():
    from datetime import date as _d, timedelta as _td
    futuro = (_d.today() + _td(days=10)).isoformat()
    outro_dia = (_d.today() + _td(days=12)).isoformat()
    ts = MagicMock(); ts.agenda.return_value = []
    ts.detalhe_agendamento.return_value = {"id": 50, "idPcte": 6741, "data": futuro, "hora": "12:00:00", "status": 0}
    conv = {"id": "c1", "frente": "leads_perdidos", "id_agendamento_tisaude": 50, "horarios_oferecidos": [f"{outro_dia} 15:00"]}
    saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 6741, "profissional": "dra_luciana", "data": outro_dia, "hora": "15:00"}, _ctx(conv, ts))
    assert erro and "reagendar" in saida
    ts.agendar_consulta.assert_not_called()
    # desmarcada (ex.: cancelada pela clínica) ou de outra pessoa: pode agendar
    for det in ({"id": 50, "idPcte": 6741, "data": futuro, "hora": "12:00:00", "status": -2}, {"id": 50, "idPcte": 999, "data": futuro, "hora": "12:00:00", "status": 0}):
        ts.detalhe_agendamento.return_value = det; ts.agendar_consulta.return_value = {"id": 51, "status": 0}
        conv = {"id": "c1", "frente": "leads_perdidos", "id_agendamento_tisaude": 50, "horarios_oferecidos": [f"{outro_dia} 15:00"]}
        saida, erro = ferramentas_ia.executar("agendar_consulta", {"id_paciente": 6741, "profissional": "dra_luciana", "data": outro_dia, "hora": "15:00"}, _ctx(conv, ts))
        assert not erro and '"id_agendamento": 51' in saida


def test_prompt_nota_fiscal_nao_e_fracionada():
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("- **Dividir a nota fiscal em duas ou mais"))
    assert "não realizamos o fracionamento de notas fiscais" in regra and "sem `sinalizar_revisao`" in regra
    kb = (config.RAIZ / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    assert "Nota fiscal não é fracionada" in kb


def test_prompt_nome_do_lead_com_moderacao():
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("- **Nome do lead com moderação"))
    assert "nunca em duas respostas seguidas" in regra and "não copie essa frequência" in regra


def test_prompt_chegar_antes_e_trabalhar_na_clinica():
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("**Chegar mais cedo e esperar ou trabalhar na clínica"))
    assert "Pode vir, sim!" in regra and "sem `sinalizar_revisao`" in regra and "não repita isso nas respostas seguintes" in regra
    kb = (config.RAIZ / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    assert "Chegar bem antes e esperar ou trabalhar na clínica" in kb


def test_prompt_pagamento_so_em_reais():
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("- **Pagamento em outra moeda"))
    assert "exclusivamente com pagamentos em moeda nacional (Real – R$)" in regra and "sem `sinalizar_revisao`" in regra
    kb = (config.RAIZ / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    assert "Só moeda nacional" in kb


def test_prompt_wifi_da_clinica():
    """24/11/2026 (clínica): tem Wi-Fi, sim; a Celeste responde sozinha, sem "vou confirmar com a equipe"."""
    from pathlib import Path
    raiz = Path(__file__).resolve().parents[1]
    p = (raiz / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    assert "Wi-Fi: a clínica tem, sim (decisão da clínica, 24/11/2026)" in p
    assert "Você pode usar o Wi-Fi da clínica enquanto espera." in p
    assert "Não prometa sala privativa, mesa, tomada nem refeição" in p and "mesa, Wi-Fi, tomada" not in p
    k = (raiz / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    assert "A clínica tem Wi-Fi e o paciente pode usar enquanto espera" in k and "mesa de trabalho, Wi-Fi" not in k


def test_prompt_pergunta_direta_sem_emoji():
    """24/11/2026 (clínica): resposta a pergunta direta sai sem emoji; os modelos de resposta direta não trazem emoji."""
    from pathlib import Path
    p = (Path(__file__).resolve().parents[1] / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    assert "Resposta a uma pergunta direta sai sem emoji" in p
    assert "Tem, sim! Você pode usar o Wi-Fi da clínica enquanto espera." in p
    assert "Pode vir, sim! Não temos uma sala reservada" in p
    assert "Tem, sim! 😊" not in p and "Pode vir, sim! 😊" not in p and "Anotado! 😊" not in p


def test_video_do_tomatinho_vai_com_a_frase_que_liga_a_consulta():
    """25/11/2026: o vídeo `como_funciona_consulta` é o do tomatinho (tratamento do folículo), agora `tratamento_foliculo`. É o que as
    atendentes mandam quando o lead pergunta como é a consulta, sempre seguido de "Como é mostrado no vídeo, na consulta...". A Celeste
    não o anuncia como explicação da consulta e escreve a frase depois do vídeo."""
    from pathlib import Path
    from celeste.comum import config
    raiz = Path(__file__).resolve().parents[1]
    videos = config.parametros()["videos"]
    v = videos["tratamento_foliculo"]
    assert "como_funciona_consulta" not in videos and v["url"].endswith("/tratamento_foliculo.mp4")
    assert "tomatinho" in v["descricao"] and "tricoscopia" not in v["descricao"] and "como é a consulta" in v["quando"]
    p = (raiz / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    k = (raiz / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    frase = "Como é mostrado no vídeo, na consulta a Dra. Luciana entende qual é a causa da queda ou a doença capilar e trata diretamente o folículo piloso"
    assert "como_funciona_consulta" not in p and "como_funciona_consulta" not in k
    assert "Quer que eu te mande um vídeo rápido da Dra. Luciana explicando como funciona a consulta" not in p
    assert 'Quer ver um vídeo curto da Dra. Luciana mostrando como tratamos o folículo?" (`tratamento_foliculo`)' in p
    assert frase in p and frase in k and "o sistema entrega o vídeo entre eles" in p
    assert "Não existe vídeo" not in p and "Não existe vídeo" not in k and "| tratamento_foliculo |" in k


def test_base_diz_que_a_clinica_faz_reglow():
    """08/12/2026 (clínica): a Celeste respondia "vou confirmar com a equipe" quando perguntavam do Reglow. A clínica faz."""
    kb = (config.RAIZ / "knowledge" / "01-base-conhecimento-clinica.md").read_text(encoding="utf-8")
    assert "Reglow: a clínica realiza" in kb and "material biológico do próprio paciente" in kb
    linha = next(l for l in kb.splitlines() if l.startswith("| Vocês fazem Reglow?"))
    assert "é necessário realizar uma consulta médica" in linha and "sem consultar a equipe" in linha
    from celeste.orquestrador import portao
    assert portao._GATILHOS.search("Sim, fazemos o Reglow aqui na clínica.")


SEM_STRICT = {"registrar_indicacao", "criar_paciente"}   # 10/12/2026: criar_paciente ganhou celular e passaporte


def test_numero_de_ferramentas_strict_nao_cresce_sem_teste_na_api():
    """08/12/2026: a 18ª ferramenta strict (registrar_indicacao) estourou o limite de gramática da API ("compiled grammar is too
    large") e toda resposta deu erro 400 até o rollback. Ferramenta nova entra sem strict, salvo se testada contra a API antes."""
    strict = [f["name"] for f in ferramentas_ia.FERRAMENTAS if f.get("strict")]
    assert "registrar_indicacao" not in strict
    assert len(strict) <= 17, strict


def test_conversa_liberada_pela_equipe_ou_indicada(monkeypatch):
    """09/12/2026: a equipe pode passar para a Celeste um contato fora da base (ex.: escreveu espontaneamente no número antigo)."""
    import sys
    import google.cloud.firestore as fs
    monkeypatch.setattr(fs, "Client", lambda **k: None)
    sys.modules.pop("celeste.orquestrador.app", None)
    from celeste.orquestrador import app as orq
    assert orq._liberada({"liberada_pela_equipe": {"em": "x"}})
    assert orq._liberada({"indicado_por": {"conversa_id": "a"}})
    assert not orq._liberada({"frente": "leads_perdidos"})


def test_balao_repetido_depois_da_ferramenta_sai():
    """09/12/2026 (caso final 2513): mesmo texto antes e depois de atualizar_status, só sem o emoji."""
    a = "Combinado, Lidia! Faz todo o sentido se programar com calma. No comecinho de janeiro te chamo 💛"
    b = "Combinado, Lidia! Faz todo o sentido se programar com calma. No comecinho de janeiro te chamo"
    assert motor.sem_repetidos([a, b]) == [a]
    assert motor.sem_repetidos(["Oi!", "Tudo bem?"]) == ["Oi!", "Tudo bem?"]


def test_duas_opcoes_um_horario_cedo_e_um_tarde():
    """09/12/2026 (caso final 9317): 'de segunda a sexta' → um horário mais cedo e um mais tarde, não 16h e 17h."""
    dra = [{"data": "2027-01-12", "hora": h} for h in ("16:00", "17:00")] + [{"data": "2027-01-13", "hora": h} for h in ("12:00", "15:00")]
    out = ferramentas_ia.selecionar_prioridade([("dra_luciana", dra), ("dr_lucas", [])], 2)
    assert [(h["data"], h["hora"]) for h in out] == [("2027-01-12", "16:00"), ("2027-01-13", "12:00")]
    mesmo_dia = [{"data": "2027-01-12", "hora": h} for h in ("12:00", "13:00", "17:00")]
    out = ferramentas_ia.selecionar_prioridade([("dra_luciana", mesmo_dia)], 2)
    assert [h["hora"] for h in out] == ["12:00", "17:00"]
    so_tarde = [{"data": "2027-01-12", "hora": h} for h in ("16:00", "17:00")]
    assert [h["hora"] for h in ferramentas_ia.selecionar_prioridade([("dra_luciana", so_tarde)], 2)] == ["16:00", "17:00"]
    tres = ferramentas_ia.selecionar_prioridade([("dra_luciana", mesmo_dia)], 3)   # consulta cancelada pela clínica: 3 mais próximos
    assert [h["hora"] for h in tres] == ["12:00", "13:00", "17:00"]



def test_mktzap_encaminhar_sem_botao():
    """09/12/2026 (caso final 1482): no número oficial a Celeste prometia um botão que não existe."""
    assert "Nunca fale em botão" in prompt.contexto_lead({"canal": "mktzap", "contato": "5511900000000"})
    assert "Nunca fale em botão" not in prompt.contexto_lead({"contato": "5511900000000"})


def test_cadastro_minimo_so_nome_e_cpf(monkeypatch):
    """09/12/2026 (clínica): pré-cadastro só com nome e CPF; 10/12/2026: para todos os leads, com celular e passaporte."""
    from celeste.comum import cadastro_minimo
    assert cadastro_minimo.ativo_para({"contato": "5511999405671"})
    assert cadastro_minimo.ativo_para({"contato": "5511900000000"})
    assert "CADASTRO SIMPLIFICADO" in prompt.contexto_lead({"contato": "5511900000000"})
    ctx_c = prompt.contexto_lead({"contato": "5511900000000"})
    assert "SÓ se o lead disser que é estrangeiro" in ctx_c and "Se for estrangeiro, pode ser" not in ctx_c   # 10/12: passaporte só se ele disser
    assert cadastro_minimo.celular({"celular": "(19) 98887-0470"}, "5511999405671") == "19988870470"
    assert cadastro_minimo.celular({"celular": "+55 19 98887-0470"}, "x") == "19988870470"
    assert cadastro_minimo.celular({"celular": ""}, "5511999405671") == "5511999405671"
    assert cadastro_minimo.passaporte({"passaporte": "ab 123-456"}) == "AB123456"
    assert "NUNCA peça o celular" in prompt.contexto_lead({"contato": "5519988870470"})   # 10/12: celular vem do MarketZap
    assert "peça também o celular" in prompt.contexto_lead({"contato": ""})
    d = cadastro_minimo.completar({"nome": "ANA SOUZA", "cpf": "12345678909", "nascimento": "", "email": "", "cep": "", "numero": "", "complemento": "", "como_conheceu": ""})
    assert d["cpf"] == "12345678909" and d["nascimento"] == "" and d["email"] and d["como_conheceu"]   # 10/12: nascimento em branco
    assert d["cep"] == "" and d["numero"] == ""   # 10/12/2026 (usuário): endereço em branco, nunca o da clínica
    assert cadastro_minimo.completar({"email": "a@b.com"})["email"] == "a@b.com"


def test_imagem_de_referencia_so_fica_marcada_depois_do_envio_real():
    """09/12/2026 (caso Heide): a resposta com a imagem foi descartada (mensagem nova do lead) e a imagem ficou como enviada."""
    import importlib, sys
    from unittest.mock import MagicMock
    from google.cloud import firestore as fs
    orig = fs.Client
    fs.Client = MagicMock()
    try:
        sys.modules.pop("celeste.orquestrador.app", None)
        app = importlib.import_module("celeste.orquestrador.app")
    finally:
        fs.Client = orig
    ref, conv = MagicMock(), {}
    app._atualizar_conversa(ref, conv, {"imagens_referencia_enviadas": ["x.jpg"], "status": "Em conversa"})
    assert conv["imagens_referencia_enviadas"] == ["x.jpg"]
    ref.set.assert_called_once_with({"status": "Em conversa"}, merge=True)


def test_consulta_ja_agendada_agradece_encerra_e_sai_dos_lembretes():
    # 10/12/2026 (caso real): "Ela já agendou, me disse aqui" → a conversa ficou aberta e o lead recebeu "Aguardo seu retorno" e "Gabriel?".
    # Decisão da clínica: consulta já marcada (dele ou do familiar) = agradecer, encerrar e fechar o atendimento no MarketZap.
    from celeste.jobs import lembretes
    from celeste.orquestrador import ferramentas_ia
    pr = (config.RAIZ / "prompts" / "leads-perdidos-v0.md").read_text(encoding="utf-8")
    regra = next(l for l in pr.splitlines() if l.startswith("- **Consulta já agendada: agradeça e encerre"))
    assert '`atualizar_status` com "Consulta já agendada"' in regra and "`[sem resposta]`" in regra and "um balão só" in regra
    ferr = next(f for f in ferramentas_ia.FERRAMENTAS if f["name"] == "atualizar_status")
    assert "Consulta já agendada" in ferr["input_schema"]["properties"]["status"]["enum"] and "Consulta já agendada" in ferr["description"]
    assert "Consulta já agendada" in lembretes.STATUS_FINAIS
    ok, motivo = lembretes.elegivel({"frente": "leads_perdidos", "aberta": True, "status": "Consulta já agendada"}, None)
    assert not ok
    assert config.parametros()["leads_perdidos"]["recontato_por_status_ia"]["Consulta já agendada"] is None
    gravado = {}
    ctx = ferramentas_ia.Contexto({"contato": "5511999990000"}, "5511999990000", None, None, None, None, gravado.update)
    ferramentas_ia.executar("atualizar_status", {"status": "Consulta já agendada", "data_retorno": ""}, ctx)
    assert gravado["status"] == "Consulta já agendada" and gravado["aberta"] is False and ctx.encerrar is True



def test_criar_paciente_sem_endereco_e_reserva_se_o_tisaude_recusar():
    # 10/12/2026 (usuário): "pode deixar vazio mesmo" — o endereço da clínica só entra se o TI Saúde recusar o cadastro sem endereço
    from celeste.ferramentas import tisaude
    ts = MagicMock(); ts.buscar_paciente.return_value = None
    ts.criar_paciente.side_effect = [tisaude.TiSaudeErro("POST /paciente/salvar: HTTP 422 {'error': 'cep'}"), {"id": 7001}]
    conv = {"id": "c1"}; ctx = _ctx(conv, ts); ctx.atualizar = lambda campos: conv.update(campos)
    ctx.viacep = lambda cep: {"endereco": "AV REP DO LIBANO", "bairro": "VILA NOVA CONCEICAO", "cidade": "SAO PAULO", "uf": "SP"} if cep == "04502001" else {}
    e = {"nome": "Maria Aparecida Souza", "cpf": "", "nascimento": "", "sexo": "Feminino", "email": "", "como_conheceu": "", "cep": "", "numero": "",
         "complemento": "", "responsavel": "", "parentesco_responsavel": "", "cpf_responsavel": "", "dados_genericos": True}
    saida, erro = ferramentas_ia.executar("criar_paciente", e, ctx)
    assert not erro and '"id": 7001' in saida
    primeira, segunda = (c.args[0] for c in ts.criar_paciente.call_args_list)
    assert primeira["cep"] == "" and primeira["endereco"] == ""
    assert segunda["cep"] == "04502001" and segunda["n"] == "886" and segunda["cidade"] == "SAO PAULO"
    assert conv["endereco_reserva_usado"] is True


def test_tisaude_criar_paciente_aceita_endereco_vazio():
    from celeste.ferramentas import tisaude
    ts = tisaude.TiSaude.__new__(tisaude.TiSaude)
    enviados = {}
    ts._req = lambda m, c, *, params=None, data=None, **kw: (enviados.update(data) or {"id": 7002})
    r = ts.criar_paciente({"nome": "Maria Souza", "cpf": "", "nascimento": "", "sexo": "Feminino", "celular": "11999990000", "email": "a@b",
                           "indicado": "DRA. LUCIANA PASSONI", "cep": "", "n": ""})
    assert r["id"] == 7002 and enviados["cep"] == "" and enviados["endereco"] == "" and enviados["uf"] == ""



def test_versao_trocada_sem_mensagem_nova_nao_descarta_a_resposta():
    """16/12/2026 (caso final 1500): duas mensagens seguidas do lead novo; a outra tarefa desistiu por causa da marca, então esta
    resposta é a única e não pode ser descartada. Com mensagem que ela não leu, descarta (a tarefa nova responde)."""
    from unittest.mock import MagicMock
    from celeste.orquestrador import app as orq

    def ref_com(marca, mensagens):
        ref = MagicMock(); ref.get.return_value.to_dict.return_value = {"respondendo": marca}
        docs = []
        for i, m in mensagens:
            d = MagicMock(); d.id = i; d.to_dict.return_value = m; docs.append(d)
        ref.collection.return_value.order_by.return_value.stream.return_value = docs
        return ref
    lead = {"direcao": "lead", "tipo": "text", "texto": "oi"}
    marca = {"wamid": "w2", "versao": "v1"}
    assert orq._so_eu_respondo(ref_com(marca, [("w1", lead), ("w2", lead)]), "w2", "v1") is True
    assert orq._so_eu_respondo(ref_com(marca, [("w1", lead), ("w2", lead), ("w3", lead)]), "w2", "v1") is False   # chegou outra: descarta
    assert orq._so_eu_respondo(ref_com({"wamid": "w2", "versao": "v2"}, [("w2", lead)]), "w2", "v1") is False     # a marca é de outra tarefa
    assert orq._so_eu_respondo(ref_com(marca, [("w2", lead)]), None, "v1") is False
