# -*- coding: utf-8 -*-
"""Regras de carga e de disparo, sem rede."""
from datetime import datetime, timedelta, timezone

import pytest

from celeste.jobs import base_leads, disparos

AGORA = datetime(2026, 10, 13, 14, 0, tzinfo=timezone.utc)  # terça 11h em SP


@pytest.mark.parametrize("bruto,esperado", [
    ("+55 (11) 99999-0000", "5511999990000"),
    ("11999990000", "5511999990000"),
    ("551199990000", "5511999990000"),      # 55 + DDD + 8 dígitos → insere o 9
    ("1199990000", "5511999990000"),
    ("0011999990000", "5511999990000"),
    ("999990000", None), ("", None), (None, None),
])
def test_normalizar_celular(bruto, esperado):
    assert base_leads.normalizar_celular(bruto) == esperado


def test_primeiro_nome():
    assert base_leads._primeiro_nome("MARIA DA SILVA") == "Maria"
    assert base_leads._primeiro_nome("  ") == ""
    assert base_leads._primeiro_nome("Laís✨ 22") == "Laís"
    assert base_leads._primeiro_nome("A. Carlos") == "Carlos"


def test_sql_usa_filtros_do_yaml():
    from celeste.comum import config
    sql = base_leads.sql_base(config.parametros()["leads_perdidos"])
    assert "'Não quer'" in sql and "INTERVAL 4 MONTH" in sql and "INTERVAL 3 MONTH" in sql and "QUALIFY ROW_NUMBER()" in sql
    assert "INTERVAL" not in base_leads.sql_base(config.parametros()["leads_perdidos"], com_janela=False)
    ex = base_leads.sql_excluidos_pela_clinica(config.parametros()["leads_perdidos"])
    assert "sistemaweb_perdidos" in ex and "'Não quer'" in ex


def _lead(**k):
    base = {"elegivel": True, "opt_out": False, "status_ia": "Não contatado", "passo": 0, "ultimo_template_em": None,
            "canal_esteira": "mktzap"}   # 07/12/2026: a esteira é do número oficial; quem vem do número antigo tem teste próprio (test_passagem)
    base.update(k)
    return base


def test_esteira_segue_cadencia_da_atendente_de_referencia():
    # 06/11/2026 (clínica): T1 → +1 d T2 (vídeo) → T4 (encerramento); o T3 saiu da esteira. 10/12/2026: T4 no dia seguinte ao T2 (era +3 d)
    d0 = disparos.decidir(_lead(), AGORA)
    assert d0 and d0.template == "T1" and d0.novo_passo == 1
    assert disparos.decidir(_lead(status_ia="Template enviado (1°)", passo=1, ultimo_template_em=AGORA - timedelta(hours=20)), AGORA) is None
    d2 = disparos.decidir(_lead(status_ia="Template enviado (1°)", passo=1, ultimo_template_em=AGORA - timedelta(days=1)), AGORA)
    assert d2 and d2.template == "T2" and d2.novo_passo == 2
    assert disparos.decidir(_lead(status_ia="Template enviado (2°)", passo=2, ultimo_template_em=AGORA - timedelta(hours=20)), AGORA) is None
    d4 = disparos.decidir(_lead(status_ia="Template enviado (2°)", passo=2, ultimo_template_em=AGORA - timedelta(days=1)), AGORA)
    assert d4 and d4.template == "T4" and d4.novo_passo == 3 and d4.novo_ciclo == 1
    # quem já recebeu o T3 no modelo antigo (passo 3) está no fim da esteira: pausa, não recebe T4 de novo pela esteira
    assert disparos.decidir(_lead(status_ia="Template enviado (2°)", passo=3, ciclos=1, ultimo_template_em=AGORA - timedelta(hours=12)), AGORA) is None   # 24/11/2026: sem pausa; só não sai no mesmo dia do T4


def test_pausa_e_reinicio_da_esteira():
    # 24/11/2026 (clínica): sem pausa entre os ciclos (o T1 volta 1 dia depois do T4) e sem limite de ciclos; só o opt-out tira da esteira
    fim = _lead(status_ia="Template enviado (1°)", passo=4, ciclos=1, ultimo_template_em=AGORA - timedelta(hours=12))
    assert disparos.decidir(fim, AGORA) is None                                           # mesmo dia do T4: nada
    fim["ultimo_template_em"] = AGORA - timedelta(days=1, hours=1)
    r = disparos.decidir(fim, AGORA)
    assert r and r.template == "T1" and r.novo_passo == 1 and r.novo_ciclo == 2
    fim2 = _lead(status_ia="Template enviado (1°)", passo=4, ciclos=2, ultimo_template_em=AGORA - timedelta(days=16))
    r2 = disparos.decidir(fim2, AGORA)
    assert r2 and r2.template == "T1" and r2.novo_passo == 1 and r2.novo_ciclo == 3
    r7 = disparos.decidir(dict(fim2, ciclos=7), AGORA)
    assert r7 and r7.template == "T1" and r7.novo_ciclo == 8
    assert disparos.decidir(dict(fim2, opt_out=True), AGORA) is None                      # opt-out: fora
    assert disparos.decidir(dict(fim2, ultima_msg_lead_em=AGORA - timedelta(days=20)), AGORA) is None   # respondeu: fora da esteira (regra de 29/10)


def test_templates_sao_os_da_clinica():
    from celeste.jobs import templates_texto as tt
    assert set(tt.TEMPLATES) == {"T1", "T2", "T2r", "T3", "T4", "TR", "TL"}   # 09/11/2026: TL = retomada de conversa em aberto
    assert tt.TEMPLATES["TR"]["nome"] == "retorno_combinado" and tt.parametros("TR", "Ana") == ["Ana"] and "[botões" not in tt.renderizar("TR", "Ana")
    # 07/12/2026 (clínica): T1 do número oficial, sem imagem e SEM variável de data ("há alguns dias" é texto fixo)
    assert "o seu atendimento ficou em aberto" in tt.TEMPLATES["T1"]["corpo"] and "há alguns dias" in tt.TEMPLATES["T1"]["corpo"]
    assert "{2}" not in tt.TEMPLATES["T1"]["corpo"] and "segue pendente" in tt.TEMPLATES["T2r"]["corpo"]
    assert tt.TEMPLATES["T2r"]["botoes"] == ["Quero continuar", "Agora não"] and "SAIR" not in tt.renderizar("T2", "Ana")
    assert "ainda está pendente" in tt.TEMPLATES["T3"]["corpo"] and "vamos encerrar" in tt.TEMPLATES["T4"]["corpo"]
    assert tt.TEMPLATES["T4"]["botoes"] == ["Sim, tenho interesse", "Encerrar solicitação"] and tt.parametros("T4", "Ana") == ["Ana"]
    assert tt.parametros("T1", "Ana") == ["Ana"] and tt.parametros("T2", "Ana") == ["Ana"] and tt.parametros("T3", "Ana") == ["Ana"]
    t1 = tt.renderizar("T1", "Ana")
    assert t1.startswith("Olá, Ana! Aqui é a Celeste, da Passoni Clinic.") and "SAIR" not in t1
    assert "[botões: Sim, pode continuar · Não tenho interesse]" in t1
    assert "imagem" not in tt.TEMPLATES["T1"] and "imagem" not in tt.TEMPLATES["T2"]
    assert [tt.TEMPLATES[c]["nome"] for c in ("T1", "T2", "T4")] == [
        "celeste_1_atendimento_em_aberto", "celeste_2_video_dra_luciana", "celeste_3_solicitacao_encerramento"]
    assert tt.renderizar("T4", "Ana").startswith("Olá, Ana. Como não tivemos")


def test_template_com_imagem_no_cabecalho():
    from celeste.ferramentas import meta as m
    cli = m.Meta.__new__(m.Meta); enviados = {}
    cli._post = lambda caminho, corpo: (enviados.update(corpo) or {"messages": [{"id": "wamid-t"}]})
    assert cli.enviar_template("5511", "resgate_queda_3cm", ["Ana"], imagem_cabecalho="https://x/t1.jpg") == "wamid-t"
    comp = enviados["template"]["components"]
    assert comp[0] == {"type": "header", "parameters": [{"type": "image", "image": {"link": "https://x/t1.jpg"}}]}
    assert comp[1]["parameters"] == [{"type": "text", "text": "Ana"}]
    cli.enviar_template("5511", "resgate_solicitacao_segue_pendente", ["Ana"])
    assert [c["type"] for c in enviados["template"]["components"]] == ["body"]


def test_t2_so_para_quem_nao_respondeu_o_t1():
    from celeste.jobs import templates_texto as tt
    # 29/10/2026 (decisão da clínica): T2 = vídeo, só para quem não escreveu nada; status pode continuar "Template enviado (1°)"
    base = dict(status_ia="Template enviado (1°)", passo=1, ultimo_template_em=AGORA - timedelta(days=1))
    assert disparos.decidir(_lead(**base), AGORA).template == "T2"
    assert disparos.config.parametros()["disparos"]["templates"]["T2"] == "celeste_2_video_dra_luciana"   # 07/12/2026: número oficial
    assert disparos.decidir(_lead(**base, respondeu_em=AGORA - timedelta(hours=5)), AGORA) is None        # resposta automática conta
    assert disparos.decidir(_lead(**base, ultima_msg_lead_em=AGORA - timedelta(hours=5)), AGORA) is None
    assert disparos.decidir(_lead(**base, falha_entrega=131050), AGORA) is None    # parou de receber marketing
    assert disparos.decidir(_lead(**base, falha_entrega=131026), AGORA) is None    # número não recebe
    assert disparos.decidir(_lead(**base, falha_entrega=130472), AGORA).template == "T2"   # experimento da Meta: nunca viu o T1
    # quem respondeu e parou volta pelo T2 antigo (T2r), não pelo vídeo
    agora_nao = _lead(status_ia="Agora não", passo=1, ultimo_template_em=AGORA - timedelta(days=2), ultima_msg_lead_em=AGORA - timedelta(days=2))
    assert disparos.decidir(agora_nao, AGORA).template == "T2r"
    assert tt.renderizar("T2", "Ana").startswith("Olá, Ana! É natural pesquisar mais de uma clínica")   # a Meta não aceita corpo iniciado por variável
    assert any(h["nome"] == "resgate_video_solicitacao_pendente_v3" and h["em_uso_ate"] == "2026-12-07" for h in tt.HISTORICO)
    assert "[botões: Quero ver o vídeo · Não tenho interesse]" in tt.renderizar("T2", "Ana")
    assert tt.METADADOS["T2"] ["sem_interesse"] == ["Não tenho interesse"] and tt.METADADOS["T2"]["com_interesse"] == ["Quero ver o vídeo"]
    assert any(h["nome"] == "resgate_video_solicitacao_pendente" and h["em_uso_ate"] == "2026-11-06" for h in tt.HISTORICO)   # a v1 fica no de-para do funil
    assert tt.TEMPLATES["T2"]["video_botao"] == "dra_luciana" and tt.parametros("T2", "Ana") == ["Ana"]


def test_completar_resposta_e_entrega():
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    db = MagicMock()
    docs = {"conversas/c1": {"primeira_msg_lead_em": AGORA}, "status_entrega/w1": {"status": "failed", "erros": [{"code": 131050}]}}
    db.collection.side_effect = lambda col: SimpleNamespace(document=lambda i: SimpleNamespace(
        get=lambda: SimpleNamespace(to_dict=lambda: docs.get(f"{col}/{i}"))))
    lead = {"passo": 1, "status_ia": "Template enviado (1°)", "conversa_id": "c1", "templates_enviados": [{"wamid": "w1"}]}
    disparos._completar_resposta_e_entrega(db, lead)
    assert lead["respondeu_em"] == AGORA and lead["falha_entrega"] == 131050
    novo = {"passo": 0, "status_ia": "Não contatado"}
    disparos._completar_resposta_e_entrega(db, novo)
    assert "respondeu_em" not in novo


def test_quem_respondeu_sai_da_esteira():
    for st in ("Em conversa", "Agendado", "Receiteiro", "Mora em outro País", "Não quer (opt-out)", "Encaminhado à recepção", "Não é lead"):
        assert disparos.decidir(_lead(status_ia=st, passo=1, ultimo_template_em=AGORA - timedelta(days=30)), AGORA) is None
    assert disparos.decidir(_lead(opt_out=True), AGORA) is None
    assert disparos.decidir(_lead(elegivel=False), AGORA) is None


def test_recontato_por_objecao():
    caro = _lead(status_ia="Achou caro", passo=1, ultimo_template_em=AGORA - timedelta(days=31), ultima_msg_lead_em=AGORA - timedelta(days=29))
    assert disparos.decidir(caro, AGORA) is None          # 30 dias após a última msg do lead
    caro["ultima_msg_lead_em"] = AGORA - timedelta(days=30)
    assert disparos.decidir(caro, AGORA).template == "T1"   # "Achou caro" → tempo é cabelo
    data = _lead(status_ia="Vamos retornar na data solicitada", passo=1, ultimo_template_em=AGORA - timedelta(days=10), proximo_recontato_em="2026-10-13")
    assert disparos.decidir(data, AGORA) is None   # 27/10/2026: a esteira não trata mais esse status; é do job de retornos
    data["proximo_recontato_em"] = "2026-10-20"
    assert disparos.decidir(data, AGORA) is None


def test_horario_de_disparo():
    from zoneinfo import ZoneInfo
    sp = ZoneInfo("America/Sao_Paulo")
    # 07/12/2026 (clínica): rodadas das 11h e da noite, todos os dias. 10/12/2026: noite às 19h30, aberta por 2,5 h
    assert not disparos.dentro_do_horario(datetime(2026, 12, 8, 19, 10, tzinfo=sp)) and disparos.dentro_do_horario(datetime(2026, 12, 8, 19, 30, tzinfo=sp))
    assert disparos.dentro_do_horario(datetime(2026, 12, 8, 11, 0, tzinfo=sp)) and disparos.dentro_do_horario(datetime(2026, 12, 8, 12, 59, tzinfo=sp))
    assert disparos.dentro_do_horario(datetime(2026, 12, 8, 21, 30, tzinfo=sp))
    assert not disparos.dentro_do_horario(datetime(2026, 12, 8, 9, 50, tzinfo=sp)) and not disparos.dentro_do_horario(datetime(2026, 12, 8, 16, 0, tzinfo=sp))   # 16/12/2026: manhã até as 16h
    assert not disparos.dentro_do_horario(datetime(2026, 12, 8, 22, 0, tzinfo=sp))
    assert disparos.dentro_do_horario(datetime(2026, 12, 12, 11, 30, tzinfo=sp)) and disparos.dentro_do_horario(datetime(2026, 12, 13, 20, 5, tzinfo=sp))   # sábado e domingo
    # sem rodadas, vale a faixa de horário de antes
    sem = dict(disparos.config.parametros()["disparos"], rodadas=[])
    assert disparos.dentro_do_horario(datetime(2026, 10, 13, 10, 0, tzinfo=sp), sem)
    assert not disparos.dentro_do_horario(datetime(2026, 10, 13, 18, 30, tzinfo=sp), sem)
    assert disparos.dentro_do_horario(datetime(2026, 10, 17, 10, 0, tzinfo=sp), sem)      # sábado: desde 06/11/2026 a esteira roda todos os dias


def test_rotinas_consulta_decidir_e_parametros():
    from datetime import date
    from zoneinfo import ZoneInfo
    from celeste.jobs import rotinas_consulta as rc
    F = ZoneInfo("America/Sao_Paulo")
    base = {"status": "Agendado", "modo": "ia", "nome": "Ana Souza", "agendado_em": datetime(2026, 10, 20, 15, 0, tzinfo=F),
            "agendamento": {"data": "2026-10-29", "hora": "14:00", "profissional": "dra_luciana"}}
    assert rc.decidir(dict(base), datetime(2026, 10, 27, 10, 5, tzinfo=F)) == "C48"
    assert rc.decidir(dict(base), datetime(2026, 10, 27, 9, 0, tzinfo=F)) is None                      # antes das 10h
    assert rc.decidir(dict(base, rotinas_consulta={"C48_em": 1}), datetime(2026, 10, 27, 11, 0, tzinfo=F)) is None
    assert rc.decidir(dict(base, rotinas_consulta={"desligadas": True}), datetime(2026, 10, 27, 11, 0, tzinfo=F)) is None   # 06/11/2026: recepção já confirmou por fora
    assert rc.decidir(dict(base), datetime(2026, 10, 28, 10, 0, tzinfo=F)) == "C24"
    assert rc.decidir(dict(base, rotinas_consulta={"confirmado_em": 1}), datetime(2026, 10, 28, 10, 0, tzinfo=F)) is None   # já confirmou
    assert rc.decidir(dict(base), datetime(2026, 10, 29, 7, 30, tzinfo=F)) == "CHOJ"
    assert rc.decidir(dict(base), datetime(2026, 10, 29, 14, 10, tzinfo=F)) is None                    # consulta já passou
    assert rc.decidir(dict(base, status="Em conversa"), datetime(2026, 10, 27, 10, 5, tzinfo=F)) is None
    assert rc.decidir(dict(base, agendamento=dict(base["agendamento"], status="Cancelado")), datetime(2026, 10, 27, 10, 5, tzinfo=F)) is None
    assert rc.decidir(dict(base, agendado_em=datetime(2026, 10, 27, 9, 0, tzinfo=F)), datetime(2026, 10, 27, 10, 5, tzinfo=F)) is None  # marcou hoje
    assert rc.parametros("C48", base) == ["Ana", "quinta-feira, 29/10", "14h"]
    assert rc.parametros("CHOJ", dict(base, agendamento={"data": "2026-10-29", "hora": "09:30"})) == ["Ana", "9h30"]
    assert "quinta-feira, 29/10, às 14h" in rc.renderizar("C48", base) and "[botões: Confirmar presença · Preciso remarcar]" in rc.renderizar("C48", base)
    assert "HOJE às 14h" in rc.renderizar("CHOJ", base)


def test_lembretes_do_cadastro_30min_30min_3h_e_manha_seguinte():
    """09/12/2026 (clínica): quem deve os dados do pré-cadastro: 30 min, +30 min, +3 h e na manhã seguinte."""
    from datetime import datetime, timedelta, timezone
    from celeste.jobs import lembretes
    from celeste.orquestrador import lembretes_texto
    agora = datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc)   # 14h em São Paulo
    pedido = "Por gentileza, poderia me informar os dados abaixo para realizarmos o seu pré-cadastro e reservar o horário?"
    base = {"frente": "leads_perdidos", "aberta": True, "modo": "ia", "status": "Em conversa", "lembretes_enviados": 0,
            "ultima": {"direcao": "celeste", "tipo": "text", "texto": pedido, "em": agora - timedelta(minutes=35)},
            "janela_24h_ate": agora + timedelta(hours=20), "ultima_msg_lead_em": agora - timedelta(minutes=40),
            "primeira_msg_celeste_em": agora - timedelta(hours=1)}
    el = lambda **k: lembretes.elegivel(dict(base, **k), agora)[0]
    assert el()                                                                                   # 1º aos 30 min (geral seria 2 h)
    assert not el(ultima=dict(base["ultima"], em=agora - timedelta(minutes=20)))
    um = {"lembretes_enviados": 1, "lembrete_etapa": "cadastro", "ultima": dict(base["ultima"], texto="lembrete", em=agora - timedelta(minutes=31))}
    assert el(**um, ultimo_lembrete_em=agora - timedelta(minutes=31))                             # 2º: 30 min depois do 1º
    assert not el(**um, ultimo_lembrete_em=agora - timedelta(minutes=20))
    dois = dict(um, lembretes_enviados=2)
    assert not el(**dois, ultimo_lembrete_em=agora - timedelta(hours=2))                          # 3º: 3 h depois do 2º
    assert el(**dois, ultimo_lembrete_em=agora - timedelta(hours=3, minutes=1))
    tres = dict(um, lembretes_enviados=3)
    assert not el(**tres, ultimo_lembrete_em=agora - timedelta(hours=4))                          # mesmo dia: espera a manhã
    manha = datetime(2026, 12, 10, 12, 10, tzinfo=timezone.utc)                                   # 09h10 em São Paulo do dia seguinte
    c4 = dict(base, **tres, ultimo_lembrete_em=datetime(2026, 12, 9, 21, 0, tzinfo=timezone.utc))
    assert lembretes.elegivel(c4, manha)[0]
    assert not lembretes.elegivel(c4, manha + timedelta(hours=4))[0]                               # 13h: passou da manhã
    assert not lembretes.elegivel(dict(c4, janela_24h_ate=manha - timedelta(minutes=1)), manha)[0]  # janela fechada
    assert not lembretes.elegivel(dict(c4, lembretes_enviados=4), manha)[0]                       # no máximo 4
    assert lembretes_texto.texto_lembrete(dict(c4, nome="Ana Souza"), 4).startswith("Bom dia")


def test_lembretes_elegibilidade():
    from datetime import datetime, timedelta, timezone
    from celeste.jobs import lembretes
    agora = datetime(2026, 10, 6, 15, 0, tzinfo=timezone.utc)
    base = {"frente": "leads_perdidos", "aberta": True, "modo": "ia", "status": "Em conversa", "lembretes_enviados": 0,
            "ultima": {"direcao": "celeste", "tipo": "text", "em": agora - timedelta(hours=2)},
            "janela_24h_ate": agora + timedelta(hours=10), "ultima_msg_lead_em": agora - timedelta(hours=3),
            "primeira_msg_celeste_em": agora - timedelta(hours=4)}
    assert lembretes.elegivel(dict(base), agora)[0]
    assert not lembretes.elegivel(dict(base, ultima={"direcao": "lead", "em": agora - timedelta(hours=2)}), agora)[0]     # lead respondeu
    assert not lembretes.elegivel(dict(base, ultima={"direcao": "celeste", "tipo": "text", "em": agora - timedelta(minutes=90)}), agora)[0]  # < 2 h
    assert not lembretes.elegivel(dict(base, status="Agendado"), agora)[0]
    assert not lembretes.elegivel(dict(base, modo="humano"), agora)[0]
    assert not lembretes.elegivel(dict(base, lembretes_enviados=2), agora)[0]                          # máx. 2 por fio
    assert not lembretes.elegivel(dict(base, lembretes_enviados=1, ultimo_lembrete_em=agora - timedelta(hours=2)), agora)[0]   # < 3 h desde o 1º
    assert lembretes.elegivel(dict(base, lembretes_enviados=1, ultimo_lembrete_em=agora - timedelta(hours=4)), agora)[0]
    assert not lembretes.elegivel(dict(base, janela_24h_ate=agora - timedelta(hours=1)), agora)[0]     # fora da janela
    assert not lembretes.elegivel(dict(base, frente=None), agora)[0]
    assert not lembretes.elegivel(dict(base, ultima_msg_lead_em=None), agora)[0]                       # nunca respondeu
    assert not lembretes.elegivel(dict(base, primeira_msg_celeste_em=None), agora)[0]                  # Celeste nunca falou (só equipe)
    from zoneinfo import ZoneInfo
    sp = ZoneInfo("America/Sao_Paulo")
    assert lembretes.dentro_do_horario(datetime(2026, 10, 6, 14, 0, tzinfo=sp))
    assert lembretes.dentro_do_horario(datetime(2026, 10, 6, 21, 0, tzinfo=sp))           # 09/12/2026: lembretes até 21h
    assert lembretes.dentro_do_horario(datetime(2026, 10, 6, 8, 0, tzinfo=sp)) and not lembretes.dentro_do_horario(datetime(2026, 10, 6, 7, 0, tzinfo=sp))   # 09/12/2026: desde as 8h
    assert not lembretes.dentro_do_horario(datetime(2026, 10, 6, 22, 0, tzinfo=sp))
    assert lembretes.dentro_do_horario(datetime(2026, 10, 10, 10, 0, tzinfo=sp))       # sábado: desde 06/11/2026 os lembretes rodam todos os dias


def test_escolher_template_usa_reserva_quando_principal_nao_aprovado():
    """06/11/2026: T2 v3 (UTILITY) em análise; enquanto não aprovar, sai a v2 (MARKETING); sem checagem (None) sai o principal."""
    d = dict(disparos.config.parametros()["disparos"], templates_reserva={"T2": "resgate_video_solicitacao_pendente_v2"})
    assert disparos.escolher_template("T2", d, None) == d["templates"]["T2"]
    assert disparos.escolher_template("T2", d, {d["templates"]["T2"], "x"}) == d["templates"]["T2"]
    assert disparos.escolher_template("T2", d, {"resgate_video_solicitacao_pendente_v2"}) == "resgate_video_solicitacao_pendente_v2"
    assert disparos.escolher_template("T2", d, set()) is None
    assert disparos.escolher_template("T1", d, set()) is None and disparos.escolher_template("T1", d, {d["templates"]["T1"]}) == d["templates"]["T1"]
    from unittest.mock import MagicMock
    mt = MagicMock(); mt.templates.return_value = [{"name": "a", "status": "APPROVED"}, {"name": "b", "status": "PENDING"}]
    assert disparos.templates_aprovados(mt) == {"a"}
    mt.templates.side_effect = RuntimeError("x")
    assert disparos.templates_aprovados(mt) is None
    import celeste.jobs.templates_texto as tt
    assert any(h["nome"] == "resgate_video_solicitacao_pendente_v2" for h in tt.HISTORICO)   # a reserva também está no de-para do funil


def test_agora_nao_recebe_t2_no_dia_seguinte():
    # tocou "Agora não" no T1 (status "Agora não") e não escreveu nada → T2r 1 dia depois
    l = _lead(status_ia="Agora não", passo=1, ultimo_template_em=AGORA - timedelta(days=1, hours=1), ultima_msg_lead_em=AGORA - timedelta(hours=20))
    assert disparos.decidir(l, AGORA) is None                                  # ainda não passou 1 dia da última msg do lead
    l["ultima_msg_lead_em"] = AGORA - timedelta(days=1, minutes=5)
    r = disparos.decidir(l, AGORA)
    assert r and r.template == "T2r"   # 29/10/2026: o T2 da esteira (vídeo) é só para quem não respondeu



def test_rodada_nao_envia_com_a_base_desatualizada(monkeypatch):
    """07/12/2026: a carga da base falhou (ou é de outra origem) → a rodada não envia nada, em vez de seguir com a base antiga."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    agora = datetime.now(timezone.utc)
    def db_com(doc):
        return SimpleNamespace(collection=lambda c: SimpleNamespace(document=lambda i: SimpleNamespace(get=lambda: SimpleNamespace(to_dict=lambda: doc))))
    assert base_leads.base_em_dia(26, db_com({"em": agora - timedelta(hours=2), "origem": "segmentacao"}))
    assert not base_leads.base_em_dia(26, db_com({"em": agora - timedelta(hours=30), "origem": "segmentacao"}))   # velha
    assert not base_leads.base_em_dia(26, db_com({"em": agora - timedelta(hours=2), "origem": "funil"}))          # base da regra antiga
    assert not base_leads.base_em_dia(26, db_com(None))
    db = MagicMock()
    db.collection.return_value.document.return_value.get.return_value.to_dict.return_value = {"ativo": True, "limite_por_execucao": 100, "limite_diario": 100}
    monkeypatch.setattr(disparos.firestore, "Client", lambda project=None: db)
    monkeypatch.setattr(disparos, "dentro_do_horario", lambda agora=None, d=None: True)
    monkeypatch.setattr(base_leads, "carregar_se_velha", lambda minutos=90, dry_run=False: (_ for _ in ()).throw(RuntimeError("BigQuery fora")))
    monkeypatch.setattr(base_leads, "base_em_dia", lambda horas=26, db=None, agora=None: False)
    travou = []
    monkeypatch.setattr(disparos, "_travar", lambda db_, agora_: travou.append(1) or True)
    r = disparos.rodar()
    assert "base de leads desatualizada" in r["ignorado"] and r["enviados"] == 0 and not travou and "BigQuery fora" in r["base_recarregada"]["erro"]


def test_retorno_combinado_sai_pelo_numero_da_conversa(monkeypatch):
    """07/12/2026: o lead combinou o retorno numa conversa; o template sai pelo número dela (antigo ou oficial), não pelo da esteira."""
    from types import SimpleNamespace
    from celeste.jobs import retornos
    convs = {"c-antigo": {"contato": "5511999990000"}, "c-oficial": {"contato": "5511999990000", "canal": "mktzap"}}
    db = SimpleNamespace(collection=lambda col: SimpleNamespace(document=lambda i: SimpleNamespace(get=lambda: SimpleNamespace(to_dict=lambda: convs.get(i)))))
    pedidos = []
    monkeypatch.setattr(retornos.canal, "para_envio", lambda nome, conv=None: pedidos.append((nome, conv)) or nome)
    assert retornos.canal_do_lead(db, {"conversa_id": "c-antigo"}, "mktzap") == "meta"
    assert retornos.canal_do_lead(db, {"conversa_id": "c-oficial"}, "meta") == "mktzap" and pedidos[-1][1]["canal"] == "mktzap"
    assert retornos.canal_do_lead(db, {}, "mktzap") == "mktzap" and pedidos[-1][1] is None      # sem conversa: canal da esteira


def test_dt_hora_sem_fuso_e_sao_paulo():
    from zoneinfo import ZoneInfo
    d = disparos._dt("2026-10-27T11:30")
    assert d.hour == 11 and d.tzinfo == ZoneInfo("America/Sao_Paulo")
    lead = {"elegivel": True, "opt_out": False, "status_ia": "Vamos retornar na data solicitada", "proximo_recontato_em": "2026-10-27T11:30", "passo": 1}
    from celeste.jobs import retornos
    assert retornos.vencidos([("l1", lead)], datetime(2026, 10, 27, 11, 29, tzinfo=ZoneInfo("America/Sao_Paulo"))) == []
    assert retornos.vencidos([("l1", lead)], datetime(2026, 10, 27, 11, 30, tzinfo=ZoneInfo("America/Sao_Paulo"))) == [("l1", lead)]
    # domingo 22h também vale (decisão da clínica: sempre na hora pedida)
    dom = dict(lead, proximo_recontato_em="2026-11-01T22:00")
    assert retornos.vencidos([("l2", dom)], datetime(2026, 11, 1, 22, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))) == [("l2", dom)]
    # só data = às 10h local (02/11/2026; antes meia-noite); opt-out e outro status ficam de fora; ordem = mais antigo primeiro
    so_data = dict(lead, proximo_recontato_em="2026-10-27")
    assert disparos._dt_retorno("2026-10-27").hour == 10 and disparos._dt_retorno("2026-10-27T11:30").hour == 11
    assert retornos.vencidos([("l3", so_data)], datetime(2026, 10, 27, 9, 59, tzinfo=ZoneInfo("America/Sao_Paulo"))) == []
    fora = [("x", dict(lead, opt_out=True)), ("y", dict(lead, status_ia="Em conversa"))]
    assert [i for i, _ in retornos.vencidos([("l3", so_data), ("l1", lead)] + fora, datetime(2026, 10, 27, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo")))] == ["l3", "l1"]
    # número de teste recebe retorno combinado (02/11/2026): `vencidos` não filtra teste e `rodar` não usa mais e_teste
    import inspect
    assert retornos.vencidos([("t", dict(lead, teste=True))], datetime(2026, 10, 27, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo")))
    assert "e_teste" not in inspect.getsource(retornos.rodar)


def test_numero_de_teste_fora_de_todas_as_filas():
    # 27/10/2026: números de teste não participam de nenhuma fila nem esteira
    numeros = {"5511954884444"}
    assert disparos.e_teste({"celular": "5511954884444"}, numeros)            # lead pelo número
    assert disparos.e_teste({"contato": "5511954884444"}, numeros)            # conversa pelo número
    assert disparos.e_teste({"celular": "5511900000000", "teste": True}, numeros)
    assert not disparos.e_teste({"celular": "5511900000000"}, numeros)
    assert not disparos.e_teste({"contato": "5511900000000", "teste": False}, numeros)


def test_de_para_cobre_todos_os_templates():
    """05/11/2026: todo template em uso (e todo aposentado) tem etapa, versão e botões de interesse coerentes; chaves únicas."""
    from celeste.jobs import templates_texto as t
    linhas = t.de_para()
    chaves = [(l["codigo"], l["template"]) for l in linhas]
    assert len(chaves) == len(set(chaves))
    em_uso = {(l["codigo"], l["template"]) for l in linhas if l["em_uso"]}
    reservas = {(c, n) for c, n in (disparos.config.parametros()["disparos"].get("templates_reserva") or {}).items()}   # 06/11/2026: a reserva também conta como em uso
    assert em_uso == {(c, x["nome"]) for c, x in t.TEMPLATES.items() if not t.METADADOS[c].get("em_uso_ate")} | reservas   # cada template que a esteira usa está no de-para
    assert ("T3", "resgate_solicitacao_ainda_pendente") not in em_uso      # 06/11/2026: T3 fora da esteira
    assert set(t.METADADOS) == set(t.TEMPLATES)
    for l in linhas:
        botoes = set(l["botoes"].split(" | ")) if l["botoes"] else set()
        for campo in ("botoes_com_interesse", "botoes_sem_interesse"):
            assert set(filter(None, l[campo].split(" | "))) <= botoes, (l["template"], campo)
        assert l["etapa"] and l["versao"] >= 1 and l["em_uso_desde"]
        assert l["em_uso"] == (l["em_uso_ate"] is None)
    # uma versão por etapa em uso
    from collections import Counter
    assert max(Counter(l["codigo"] for l in linhas if l["em_uso"]).values()) == 1
    # a mesma etapa não repete número de versão
    assert len({(l["codigo"], l["versao"]) for l in linhas}) == len(linhas)


def test_publicar_funil_templates_grava_de_para_testes_e_view():
    from celeste.jobs import espelho

    class Job:
        def result(self): return self

    class BQ:
        def __init__(self): self.cargas, self.queries = {}, []
        def load_table_from_json(self, linhas, destino, job_config=None):
            self.cargas[destino.split(".")[-1]] = linhas; return Job()
        def query(self, sql): self.queries.append(sql); return Job()

    class Doc:
        def get(self): return self
        def to_dict(self): return {"numeros_teste": ["5511999405671", 5511980567117], "numeros_teste_escrita_real": ["5511999405671"]}

    class DB:
        def collection(self, nome): return self
        def document(self, nome): return Doc()

    bq = BQ()
    r = espelho.publicar_funil_templates(DB(), bq)
    assert r["templates_de_para"] == len(bq.cargas["templates_de_para"]) >= 6
    assert bq.cargas["numeros_teste"] == [{"contato": "5511980567117"}, {"contato": "5511999405671"}]
    assert len(bq.queries) == 2 and bq.queries[0].startswith("CREATE OR REPLACE VIEW `") and "vw_funil_templates" in bq.queries[0]
    assert bq.queries[1].startswith("CREATE OR REPLACE TABLE `") and ".funil_templates` AS SELECT * FROM `" in bq.queries[1]
    assert "automacoes.leads_disponibilizados_diario" in bq.queries[0] and "CELESTE MARIA" in bq.queries[0]


def test_publicar_segmentacao_perdidos_cria_view_e_tabela_com_a_regra_de_24h():
    """04/12/2026 (clínica): lead perdido = 24 h corridas; finais 0 a 4 da Celeste (o 4 entrou em 14/12/2026), 5 a 9 atendente."""
    from celeste.jobs import espelho

    class Job:
        def result(self): return self

    class BQ:
        def __init__(self): self.queries = []
        def query(self, sql): self.queries.append(sql); return Job()

    bq = BQ()
    r = espelho.publicar_segmentacao_perdidos(bq)
    assert r == {"vw_leads_perdidos_segmentacao": "ok", "leads_perdidos_segmentacao": "ok"}
    view, tabela = bq.queries
    assert view.startswith("CREATE OR REPLACE VIEW `") and ".vw_leads_perdidos_segmentacao` AS" in view
    assert tabela.startswith("CREATE OR REPLACE TABLE `") and ".leads_perdidos_segmentacao` AS SELECT * FROM `" in tabela
    assert "INTERVAL 24 HOUR" in view and "dentro_2_dias_uteis" in view   # regra nova no filtro; a antiga só para comparar
    for final, hora in ((0, 11), (1, 11), (2, 20), (3, 20), (4, 11)):
        assert f"STRUCT({final}, 'Celeste', {hora}," in view or f"STRUCT({final} AS final_celular, 'Celeste' AS responsavel, {hora} AS hora_envio," in view
    assert "COALESCE(r.responsavel, 'Atendente')" in view
    for final in (5, 6, 7, 8, 9):   # 16/12/2026 (clínica): finais 5 a 9 são da Celeste a partir de 17/12/2026 (a view liga pela data)
        assert f"STRUCT({final}, 'Celeste', 11, 'Celeste (finais 5 a 9)', DATE '2026-12-17')" in view
    assert "WHERE desde <= CURRENT_DATE('America/Sao_Paulo')" in view
    assert "numeros_teste" in view and "opt_out" in view and "'Não quer'" in view
    # só leitura da base da clínica: nada de escrita na gold
    assert "gold.leads`" in view and not any(p in view.upper() for p in ("UPDATE ", "DELETE ", "INSERT ", "MERGE "))


def test_espelho_limpa_nome_de_coluna_com_ponto():
    """05/11/2026: 'por_template.T4' (disparos_diarios) derrubava a carga do espelho no BigQuery."""
    from celeste.jobs import espelho

    class Ref:
        class parent:
            parent = None

    class Doc:
        id = "2026-11-05"; reference = Ref()
        def to_dict(self): return {"enviados": 3, "por_template.T4": 1, "por_template.T1": 2}

    assert espelho._linha(Doc()) == {"enviados": 3, "por_template_T4": 1, "por_template_T1": 2, "_id": "2026-11-05"}


def test_disparos_trava_uma_rodada_por_vez(monkeypatch):
    """08/11/2026: duas rodadas das 9h em paralelo (Scheduler repetiu o disparo) passaram do limite diário: 191 envios. Trava no Firestore."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from unittest.mock import MagicMock
    from celeste.jobs import disparos
    agora = _dt(2026, 11, 9, 12, 0, tzinfo=_tz.utc)
    assert disparos.trava_livre(None, agora) and disparos.trava_livre({"ate": None}, agora)
    assert not disparos.trava_livre({"ate": agora + _td(minutes=10)}, agora)
    assert disparos.trava_livre({"ate": agora - _td(minutes=1)}, agora)   # trava velha (processo morreu) expira sozinha
    # rodar(): com a trava ocupada, nada é enviado e nada é destravado por esta rodada
    db = MagicMock()
    db.collection.return_value.document.return_value.get.return_value.to_dict.return_value = {"ativo": True, "limite_por_execucao": 100, "limite_diario": 100}
    monkeypatch.setattr(disparos.firestore, "Client", lambda project=None: db)
    monkeypatch.setattr(disparos, "dentro_do_horario", lambda agora=None, d=None: True)
    monkeypatch.setattr(base_leads, "carregar_se_velha", lambda minutos=90, dry_run=False: None)   # a rodada recarrega a base; aqui não
    monkeypatch.setattr(base_leads, "base_em_dia", lambda horas=26, db=None, agora=None: True)
    monkeypatch.setattr(disparos, "_travar", lambda db_, agora_: False)
    destravou = []
    monkeypatch.setattr(disparos, "_destravar", lambda db_: destravou.append(1))
    r = disparos.rodar()
    assert r["ignorado"] == "outra rodada de disparos em andamento" and r["enviados"] == 0 and not destravou
    # com a trava livre, a rodada destrava ao terminar (mesmo se falhar no meio)
    monkeypatch.setattr(disparos, "_travar", lambda db_, agora_: True)
    monkeypatch.setattr(disparos, "_rodar_travado", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        disparos.rodar()
    except RuntimeError:
        pass
    assert destravou == [1]


def test_disparos_relê_o_lead_antes_de_enviar():
    """08/11/2026: 53 leads receberam o T1 duas vezes porque a 2ª rodada usava um retrato velho da fila. Antes de enviar, relê o lead."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from celeste.jobs import disparos
    t0 = _dt(2026, 11, 8, 12, 0, tzinfo=_tz.utc)
    assert not disparos.ja_recebeu_depois({}, {})                                   # nunca recebeu nada
    assert not disparos.ja_recebeu_depois({"ultimo_template_em": t0}, {"ultimo_template_em": t0})   # nada mudou
    assert disparos.ja_recebeu_depois({"ultimo_template_em": t0}, {})               # recebeu o 1º template depois do retrato
    assert disparos.ja_recebeu_depois({"ultimo_template_em": t0 + _td(minutes=1)}, {"ultimo_template_em": t0})
    assert not disparos.ja_recebeu_depois(None, {"ultimo_template_em": t0})


def test_lembrete_por_template_para_conversa_em_aberto():
    """09/11/2026 (clínica): conversa parada > 2 dias fora da janela recebe o TL uma vez; sem resposta em 5 dias, fecha."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from celeste.jobs import lembretes, templates_texto as tt
    cfg = {"ativo": True, "codigo": "TL", "status_conversa": ["Em conversa"], "dias_sem_resposta": 2, "encerrar_apos_dias": 5, "status_encerrada": "Sem resposta (conversa)"}
    agora = _dt(2026, 11, 9, 15, 0, tzinfo=_tz.utc)
    base = {"frente": "leads_perdidos", "aberta": True, "modo": "ia", "status": "Em conversa",
            "ultima_msg_lead_em": agora - _td(days=4), "janela_24h_ate": agora - _td(days=3),
            "ultima": {"direcao": "celeste", "tipo": "text", "em": agora - _td(days=3)}}
    assert lembretes.elegivel_template(dict(base), agora, cfg) == (True, "ok")
    assert not lembretes.elegivel_template(dict(base, ultima={"direcao": "celeste", "tipo": "text", "em": agora - _td(days=1)}), agora, cfg)[0]   # ainda dentro do prazo
    assert not lembretes.elegivel_template(dict(base, janela_24h_ate=agora + _td(hours=2)), agora, cfg)[0]                                   # janela aberta: lembrete por texto
    assert not lembretes.elegivel_template(dict(base, status="Agora não"), agora, cfg)[0]
    assert not lembretes.elegivel_template(dict(base, lembrete_template_em=agora - _td(days=1)), agora, cfg)[0]                               # só um por fio
    assert not lembretes.elegivel_template(dict(base, ultima_msg_lead_em=None), agora, cfg)[0]                                               # nunca respondeu: esteira
    assert not lembretes.elegivel_template(dict(base, modo="humano"), agora, cfg)[0]
    assert not lembretes.elegivel_template(dict(base, ultima={"direcao": "template", "tipo": "template", "em": agora - _td(days=3)}), agora, cfg)[0]   # última foi template (T4): esteira já cuidou
    # encerramento
    enviado = dict(base, ultima_msg_lead_em=agora - _td(days=8), lembrete_template_em=agora - _td(days=6), ultima={"direcao": "template", "tipo": "template", "em": agora - _td(days=6)})
    assert lembretes.deve_encerrar(enviado, agora, cfg)
    assert not lembretes.deve_encerrar(dict(enviado, lembrete_template_em=agora - _td(days=2)), agora, cfg)
    assert not lembretes.deve_encerrar(dict(enviado, ultima_msg_lead_em=agora - _td(days=1)), agora, cfg)   # respondeu depois do template
    assert not lembretes.deve_encerrar(dict(base), agora, cfg)
    assert "Sem resposta (conversa)" in lembretes.STATUS_FINAIS
    # template e de-para
    assert tt.TEMPLATES["TL"]["nome"] == "retomada_conversa_em_aberto" and tt.TEMPLATES["TL"]["botoes"] == ["Sim, vamos continuar", "Não tenho interesse"]
    assert tt.METADADOS["TL"]["categoria"] == "UTILITY" and tt.ETAPAS["TL"][0] == "Retomada de conversa"
    assert tt.parametros("TL", "Ana") == ["Ana"] and "Ana" in tt.renderizar("TL", "Ana")
    assert "Não tenho interesse" in disparos.config.parametros()["t1_botoes"]["sair_outros_rotulos"]   # botão de saída já é opt-out
    assert lembretes.primeiro_nome({"nome": "maria da silva"}) == "Maria" and lembretes.primeiro_nome({}) == ""
    assert disparos.config.parametros()["lembretes"]["por_template"]["ativo"] is True   # ligado em 09/11/2026 (Meta aprovou; clínica aprovou a lista)


def test_recontato_por_status_so_uma_vez():
    """13/11/2026: 'Agora não' → T2r (com botão 'Agora não') → 'Agora não' → T2r no dia seguinte, em laço. Agora o recontato sai uma vez só."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    agora = _dt(2026, 11, 13, 12, 0, tzinfo=_tz.utc)
    lead = {"elegivel": True, "opt_out": False, "status_ia": "Agora não", "passo": 2, "ciclos": 1,
            "ultimo_template_em": agora - _td(days=3), "ultima_msg_lead_em": agora - _td(days=2)}
    dec = disparos.decidir(dict(lead), agora)
    assert dec and dec.template == "T2r"                                   # 1º recontato sai normalmente
    ja = dict(lead, templates_enviados=[{"codigo": "T2r", "motivo": "recontato após 'Agora não'", "em": agora - _td(days=1)}])
    assert disparos.decidir(ja, agora) is None                              # 2º não sai
    outro = dict(lead, templates_enviados=[{"codigo": "T2r", "motivo": "recontato após 'Irá nos retornar'", "em": agora - _td(days=9)}])
    assert disparos.decidir(outro, agora) is None                           # 18/11/2026: o limite é por lead, não por status
    caro = dict(lead, status_ia="Achou caro", ultima_msg_lead_em=agora - _td(days=40), ultimo_template_em=agora - _td(days=45),
                templates_enviados=[{"codigo": "T2r", "motivo": "recontato após 'Irá nos retornar'", "em": agora - _td(days=45)}])
    assert disparos.decidir(caro, agora) is None                            # vale para qualquer status seguinte
    esteira = dict(lead, templates_enviados=[{"codigo": "T1", "motivo": "passo 1 (ciclo 1)", "em": agora - _td(days=3)}])
    assert disparos.decidir(esteira, agora).template == "T2r"               # template da esteira não conta como recontato


def test_nome_so_entra_na_mensagem_se_for_nome_de_pessoa():
    """13/11/2026 (clínica): perfil "Deus É Fiel" recebeu "Oi, Deus!" no T1 e "Aguardo seu retorno, Deus!" no lembrete.
    Nome que não é de pessoa sai da mensagem; só volta quando o lead diz o nome (registrar_nome → nome_tratamento)."""
    from celeste.comum import nomes
    from celeste.jobs import lembretes, templates_texto
    from celeste.orquestrador import lembretes_texto as lt, prompt
    for ruim in ("Deus É Fiel", "Deus😍", "Glória a Deus", "Vitória Em Cristo", "Jesus Te Ama", "ECOLIFE INTERNATIONAL", "Gratidão", "Minha Vida",
                 "Consultora Comercial", "Studio Bela", "5511999990000", "✨", "Digitando…", "", None):
        assert nomes.primeiro_nome_real(ruim) == "", ruim
    for bom, esperado in (("MARIA DA SILVA", "Maria"), ("Laís✨ 22", "Laís"), ("❤️Laura❤️", "Laura"), ("Maria de Deus", "Maria"),
                          ("A. Carlos", "Carlos"), ("Dra Manuela Melo", "Manuela"), ("josé carlos", "José"), ("~Felipe", "Felipe")):
        assert nomes.primeiro_nome_real(bom) == esperado, bom
    lead = {"nome": "Deus É Fiel", "primeiro_nome": "Deus"}                     # `primeiro_nome` antigo do cadastro não é mais usado
    assert nomes.nome_para_chamar(lead) == ""
    assert templates_texto.parametros("T1", nomes.nome_para_chamar(lead), mes="novembro")[0] == "tudo bem"
    assert "Deus" not in templates_texto.renderizar("T1", nomes.nome_para_chamar(lead), mes="novembro")
    conv = {"nome": "Deus É Fiel", "ultima": {"direcao": "celeste", "texto": "ok"}}
    assert lt.texto_lembrete(conv, 1) == "Aguardo seu retorno! 💛" and lt.texto_lembrete(conv, 2) == "Olá?"
    assert lembretes.primeiro_nome(conv) == ""
    ctx = prompt.contexto_lead(conv)
    assert "NÃO reconheceu como nome de pessoa" in ctx and "- Nome: Deus" not in ctx
    assert "- Nome: Ana Souza" in prompt.contexto_lead({"nome": "Ana Souza"})
    dito = dict(conv, nome_tratamento="marcos")                                  # o lead respondeu "com quem eu falo?"
    assert nomes.nome_para_chamar(dito) == "Marcos" and lt.texto_lembrete(dito, 1) == "Aguardo seu retorno, Marcos! 💛"
    assert lembretes.primeiro_nome(dito) == "Marcos" and "NÃO reconheceu" not in prompt.contexto_lead(dito)


def test_lembrete_template_volta_se_o_lead_respondeu_depois_e_cancelada_pela_clinica_entra():
    """19/11/2026 (clínica): (1) quem respondeu ao TL e parou de novo recebe outro TL (até 3); (2) consulta cancelada pela clínica
    e não remarcada (status ainda "Agendado") recebe lembrete por texto e TL como uma conversa em aberto."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from celeste.jobs import lembretes
    cfg = {"ativo": True, "codigo": "TL", "status_conversa": ["Em conversa"], "dias_sem_resposta": 2, "encerrar_apos_dias": 5, "max_por_conversa": 3}
    agora = _dt(2026, 11, 19, 15, 0, tzinfo=_tz.utc)
    base = {"frente": "leads_perdidos", "aberta": True, "modo": "ia", "status": "Em conversa",
            "ultima_msg_lead_em": agora - _td(days=6), "janela_24h_ate": agora - _td(days=5),
            "ultima": {"direcao": "celeste", "tipo": "text", "em": agora - _td(days=5)}, "lembrete_template_em": agora - _td(days=7)}
    assert lembretes.elegivel_template(dict(base), agora, cfg) == (True, "ok")                                   # respondeu depois do TL
    assert not lembretes.elegivel_template(dict(base, ultima_msg_lead_em=agora - _td(days=8)), agora, cfg)[0]    # não respondeu ao TL
    assert not lembretes.elegivel_template(dict(base, lembretes_template_enviados=3), agora, cfg)[0]            # teto
    assert lembretes.tl_enviados({"lembrete_template_em": agora}) == 1 and lembretes.tl_enviados({}) == 0
    assert not lembretes.deve_encerrar(dict(base), agora, cfg)                                                    # respondeu depois: não fecha
    canc = dict(base, status="Agendado", cancelada_pela_clinica={"data": "2026-11-17"}, lembrete_template_em=None)
    assert lembretes.elegivel_template(canc, agora, cfg) == (True, "ok")
    assert not lembretes.elegivel_template(dict(canc, cancelada_pela_clinica=None), agora, cfg)[0]               # agendado de verdade
    txt = dict(canc, ultima={"direcao": "celeste", "tipo": "text", "em": agora - _td(hours=3)}, ultima_msg_lead_em=agora - _td(hours=4),
               janela_24h_ate=agora + _td(hours=20), primeira_msg_celeste_em=agora - _td(days=10), lembretes_enviados=0)
    assert lembretes.elegivel(txt, agora)[0]
    assert not lembretes.elegivel(dict(txt, cancelada_pela_clinica=None), agora)[0]
    enviado = dict(canc, lembrete_template_em=agora - _td(days=6), ultima_msg_lead_em=agora - _td(days=8))
    assert lembretes.deve_encerrar(enviado, agora, cfg)


def test_achou_caro_fica_fora_dos_lembretes_e_so_e_chamado_depois_de_30_dias():
    """08/12/2026 (clínica): lead recusou pelo valor, a Celeste se despediu e mesmo assim saíram os dois lembretes do dia."""
    from celeste.comum import config
    from celeste.jobs import lembretes
    assert "Achou caro" in lembretes.STATUS_FINAIS
    ok, motivo = lembretes.elegivel({"frente": "leads_perdidos", "aberta": True, "status": "Achou caro"}, None)
    assert not ok and "Achou caro" in motivo
    ok, _ = lembretes.elegivel_template({"frente": "leads_perdidos", "aberta": True, "status": "Achou caro"}, AGORA)
    assert not ok                                                    # nem o lembrete por template dos dias seguintes
    assert config.parametros()["leads_perdidos"]["recontato_por_status_ia"]["Achou caro"] == 30
    cedo = _lead(status_ia="Achou caro", passo=1, ultimo_template_em=AGORA - timedelta(days=30), ultima_msg_lead_em=AGORA - timedelta(days=29))
    assert disparos.decidir(cedo, AGORA) is None                     # 29 dias depois da última mensagem do lead: ainda não
    depois = _lead(status_ia="Achou caro", passo=1, ultimo_template_em=AGORA - timedelta(days=32), ultima_msg_lead_em=AGORA - timedelta(days=31))
    assert disparos.decidir(depois, AGORA).template == "T1"


def test_relatorio_agendamentos_regras():
    """11/12/2026: relatório de consultas marcadas por 'marcado por' (dia e mês), com a Maria Fernanda aberta por frente."""
    from datetime import date, datetime, timezone
    from celeste.jobs import relatorio_agendamentos as ra
    # a rodada da meia-noite fecha o dia anterior; as outras são do próprio dia
    assert ra.dia_do_relatorio(datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)) == date(2026, 12, 11)    # 00h de 12/12 em São Paulo
    assert ra.dia_do_relatorio(datetime(2026, 12, 11, 13, 0, tzinfo=timezone.utc)) == date(2026, 12, 11)   # 10h
    assert ra.dia_do_relatorio(datetime(2026, 12, 12, 2, 0, tzinfo=timezone.utc)) == date(2026, 12, 11)    # 23h de 11/12
    # nomes curtos
    ap = ra.apelidos(["Maria Fernanda Oliveira Martins", "Celeste Maria", "Ingrid Cassiano", "Ingrid Souza"])
    assert ap["Maria Fernanda Oliveira Martins"] == "Maria Fernanda" and ap["Celeste Maria"] == "Celeste"
    assert ap["Ingrid Cassiano"] == "Ingrid Cassiano" and ap["Ingrid Souza"] == "Ingrid Souza"
    # frente na data da marcação (mesma regra do funil)
    d = date(2026, 12, 11)
    per = [{"frente": "Canceladas", "ini": date(2026, 12, 11), "fim": date(2026, 12, 11)},
           {"frente": "Perdidos", "ini": date(2026, 11, 20), "fim": date(2026, 11, 27)}]
    assert ra.frente_vigente(per, d) == "Canceladas"                       # na lista hoje
    assert ra.frente_vigente(per[1:], d) == "Perdidos"                     # saiu há mais de 7 dias: fora de lista = Perdidos
    assert ra.frente_vigente([], d) == "Perdidos"
    assert ra.frente_vigente([{"frente": "Orcamento", "ini": date(2026, 12, 1), "fim": date(2026, 12, 8)}], d) == "Orçamento"   # até 7 dias depois
    assert ra.frente_vigente([{"frente": "Perdidos IA", "ini": date(2026, 12, 1), "fim": d}], d) == "Perdidos"
    # texto
    r = {"dia": d, "hoje": {"celeste maria": 6, "maria fernanda oliveira martins": 2}, "frentes_hoje": {"Perdidos": 1, "Canceladas": 1},
         "mes": {"celeste maria": 16, "maria fernanda oliveira martins": 28, "ingrid cassiano": 49}, "frentes_mes": {"Perdidos": 25, "Canceladas": 3},
         "nomes": {"celeste maria": "Celeste Maria", "maria fernanda oliveira martins": "Maria Fernanda Oliveira Martins", "ingrid cassiano": "Ingrid Cassiano"},
         "colab_frentes": "maria fernanda"}
    t = ra.montar(r, datetime(2026, 12, 11, 23, 0, tzinfo=timezone.utc))   # 20h em São Paulo
    assert "11/12, 20h" in t and "*Hoje*" in t and "Celeste: 6" in t and "Total: 8" in t
    assert "Maria Fernanda: 2 (Perdidos 1 · Canceladas 1)" in t
    assert "*Dezembro (acumulado)*" in t and "Maria Fernanda: 28 (Perdidos 25 · Canceladas 3)" in t and "Total: 93" in t
    assert t.index("Ingrid: 49") < t.index("Maria Fernanda: 28") < t.index("Celeste: 16")   # mês em ordem decrescente
    t = ra.montar({**r, "hoje": {}, "frentes_hoje": {}}, datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc))
    assert "fechamento de 11/12" in t and "*Ontem*" in t and "Nenhuma consulta marcada" in t


def test_relatorio_agendamentos_soma_o_que_a_base_ainda_nao_tem(monkeypatch):
    """12/12/2026: a base do Power BI parou às 21h e a consulta que a Celeste marcou às 23h48 ficou fora do acumulado. E a remarcação
    de 11/12 (id 1, criado em 10/12) volta para o dia original, porque o id 2, criado depois, é de 10/12."""
    from datetime import date
    from unittest.mock import MagicMock
    from celeste.jobs import relatorio_agendamentos as ra
    dia = date(2026, 12, 11)
    assert ra.datas_originais({1: dia, 2: date(2026, 12, 10), 3: dia, 9: date(2026, 12, 12)}) == {1: date(2026, 12, 10), 2: date(2026, 12, 10), 3: dia, 9: date(2026, 12, 12)}
    monkeypatch.setattr(ra, "_base", lambda bq, d: [
        {"id": 1, "dia": dia, "marcadopor": "Celeste Maria", "final8": "11114973", "consulta": True},                  # remarcada em 11/12
        {"id": 2, "dia": date(2026, 12, 10), "marcadopor": "Ingrid", "final8": "", "consulta": False},                 # procedimento: só serve de régua
        {"id": 3, "dia": dia, "marcadopor": "Celeste Maria", "final8": "22227210", "consulta": True},
        {"id": 4, "dia": dia, "marcadopor": "Maria Fernanda Oliveira Martins", "final8": "33338084", "consulta": True},
        {"id": 0, "dia": date(2026, 11, 28), "marcadopor": "Ingrid", "final8": "", "consulta": True}])                 # mês passado
    ts = MagicMock()
    ts._req.return_value = [
        {"id": 1, "idPcte": 10, "idProcedimento": 5, "marcacao": "2026-12-11 07:45:41", "marcadopor": "Celeste Maria"},     # já está na base
        {"id": 5, "idPcte": 12, "idProcedimento": 264, "marcacao": "2026-12-11 19:31:03", "marcadopor": "Celeste Maria"},   # paciente de teste
        {"id": 6, "idPcte": 13, "idProcedimento": 264, "marcacao": "2026-12-11 22:10:00", "marcadopor": "Maria Fernanda Oliveira Martins"},
        {"id": 7, "idPcte": 14, "idProcedimento": 73, "marcacao": "2026-12-11 22:15:00", "marcadopor": "Ingrid"},           # não é consulta
        {"id": 8, "idPcte": 11, "idProcedimento": 5, "marcacao": "2026-12-11 23:48:00", "marcadopor": "Celeste Maria"},     # marcada depois da carga
        {"id": 9, "idPcte": 15, "idProcedimento": 5, "marcacao": "2026-12-12 00:00:20", "marcadopor": "Ingrid"}]            # já é o dia seguinte
    ts.dados_paciente.side_effect = lambda i: {11: {"nome": "ANA", "celular": "(11) 94444-8363"}, 12: {"nome": "TESTE API STATUS - APAGAR"},
                                               13: {"nome": "BIA", "celular": "11955557216"}}[i]
    monkeypatch.setattr(ra, "_periodos_por_contato", lambda bq, finais, d: {"33338084": [{"frente": "Canceladas", "ini": dia, "fim": dia}]})
    r = ra.calcular(dia, ts, MagicMock(), {"abrir_por_frente": "Maria Fernanda"})
    assert r["hoje"] == {"celeste maria": 2, "maria fernanda oliveira martins": 2}       # id 1 voltou para 10/12
    assert r["mes"] == {"celeste maria": 3, "maria fernanda oliveira martins": 2}
    assert r["frentes_hoje"] == r["frentes_mes"] == {"Canceladas": 1, "Perdidos": 1} and r["fora_da_base"] == 2
    assert ts.dados_paciente.call_count == 3   # só os de consulta que a base não conhece


def test_relatorio_agendamentos_separa_lead_novo_de_resgate():
    """14/12/2026 (clínica): na linha da Celeste, lead novo = marcou no mesmo dia em que foi criado; o resto é resgate."""
    from datetime import date, datetime, timezone
    from celeste.jobs import relatorio_agendamentos as ra
    dia = date(2026, 12, 14)
    linhas = [{"id": 1, "dia": dia, "final8": "11119872"}, {"id": 2, "dia": dia, "final8": "22228482"}, {"id": 3, "dia": date(2026, 12, 11), "final8": "33333312"},
              {"id": 4, "dia": dia, "final8": ""}]
    chegada = {1: dia, 2: date(2026, 9, 17), 3: date(2026, 12, 10)}   # criado na véspera = resgate; sem data conhecida = resgate
    hoje, mes = ra.origem_da_celeste(linhas, chegada, dia)
    assert hoje == {"Lead novo": 1, "Resgate": 2} and mes == {"Lead novo": 1, "Resgate": 3}
    r = {"dia": dia, "hoje": {"celeste maria": 3, "ingrid": 1}, "mes": {"celeste maria": 4, "ingrid": 9}, "nomes": {"celeste maria": "Celeste Maria", "ingrid": "Ingrid"},
         "colab_frentes": "maria fernanda", "frentes_hoje": {}, "frentes_mes": {}, "origem_hoje": hoje, "origem_mes": mes}
    texto = ra.montar(r, datetime(2026, 12, 14, 19, 0, tzinfo=timezone.utc))
    assert "Celeste: 3 (Lead novo 1 · Resgate 2)" in texto and "Celeste: 4 (Lead novo 1 · Resgate 3)" in texto and "Ingrid: 1\n" in texto
    assert ra._origem_txt({"Resgate": 2}) == " (Resgate 2)" and ra._origem_txt({}) == ""


def test_espelho_poe_na_frente_as_linhas_com_campo_novo():
    # 12/12/2026: campo que só aparece no fim (nota interna) derrubava a carga das mensagens no BigQuery
    from celeste.jobs import espelho
    linhas = [{"a": 1}, {"a": 2}, {"a": 3, "b": None}, {"a": 4, "interna": True}]
    assert espelho.campos_na_frente(linhas) == [{"a": 1}, {"a": 4, "interna": True}, {"a": 2}, {"a": 3, "b": None}]



def test_falhas_do_mktzap_pelo_texto_e_pausa_por_falhas_seguidas():
    """16/12/2026 (clínica): o MarketZap devolve só o texto do erro. "Mensagem não entregue" e opt-out de marketing tiram da esteira;
    3 falhas seguidas "A Meta optou por não enviar" pausam 30 dias; experimento da Meta segue."""
    from unittest.mock import MagicMock
    from celeste.jobs.status_mktzap import codigo_do_erro
    assert codigo_do_erro("Mensagem não entregue") == 131026 and codigo_do_erro("A Meta optou por não enviar essa mensagem") == 131049
    assert codigo_do_erro("O destinatário optou por não receber mais mensagens de marketing.") == 131050
    assert codigo_do_erro("Número do usuário é parte de um experimento") == 130472 and codigo_do_erro(None) is None

    def lead_com(*titulos):
        st = {f"w{i}": {"status": "failed", "erros": [{"title": t}]} if t else {"status": "read"} for i, t in enumerate(titulos)}
        db = MagicMock()
        db.collection.side_effect = lambda c: MagicMock(document=lambda i: MagicMock(get=lambda: MagicMock(to_dict=lambda: st.get(i, {}) if c == "status_entrega" else {})))
        lead = {"passo": 2, "status_ia": "Template enviado (2°)", "templates_enviados": [{"wamid": f"w{i}"} for i in range(len(titulos))]}
        disparos._completar_resposta_e_entrega(db, lead)
        return lead
    meta = "A Meta optou por não enviar essa mensagem"
    assert lead_com(None, "Mensagem não entregue")["falha_entrega"] == 131026
    tres = lead_com(meta, meta, meta)
    assert tres["falha_entrega"] == 131049 and tres["falhas_seguidas"] == 3
    assert lead_com("", meta, meta)["falhas_seguidas"] == 2
    base = dict(status_ia="Template enviado (1°)", passo=1, ultimo_template_em=AGORA - timedelta(days=1))
    assert disparos.decidir(_lead(**base, falha_entrega=131026), AGORA) is None
    assert disparos.decidir(_lead(**base, falha_entrega=131049, falhas_seguidas=3), AGORA) is None
    assert disparos.decidir(_lead(**base, falha_entrega=131049, falhas_seguidas=2), AGORA).template == "T2"
    passou = dict(base, ultimo_template_em=AGORA - timedelta(days=31))
    assert disparos.decidir(_lead(**passou, falha_entrega=131049, falhas_seguidas=3), AGORA) is not None   # depois de 30 dias tenta de novo


def test_rodada_da_manha_vai_das_10h_as_16h():
    from datetime import datetime
    d = disparos.config.parametros()["disparos"]
    em = lambda h, m: datetime(2026, 12, 17, h, m, tzinfo=disparos.FUSO)
    assert disparos.rodada_atual(em(9, 50), d) is None and disparos.rodada_atual(em(10, 0), d) == 10   # 17/12/2026: manhã a partir das 10h
    assert disparos.rodada_atual(em(15, 50), d) == 10 and disparos.rodada_atual(em(16, 0), d) is None
    assert disparos.rodada_atual(em(21, 50), d) == 19 and disparos.rodada_atual(em(22, 0), d) is None

def test_relatorio_remarcacao_no_mesmo_dia_conta_uma(monkeypatch):
    """17/12/2026: mesmo celular, mesmo dia, dois ids (desmarcou e marcou de novo) = 1 consulta. Dias diferentes ou sem celular = conta."""
    from datetime import date
    from celeste.jobs import relatorio_agendamentos as ra
    d, d2 = date(2026, 12, 16), date(2026, 12, 15)
    linhas = [{"id": 78, "dia": d, "final8": "12345773"}, {"id": 77, "dia": d, "final8": "12345773"},
              {"id": 70, "dia": d2, "final8": "12345773"}, {"id": 80, "dia": d, "final8": ""}, {"id": 81, "dia": d, "final8": ""}]
    assert [l["id"] for l in ra.sem_remarcacao_no_dia(linhas)] == [70, 78, 80, 81]

def test_fechamento_celeste_mensagem():
    """17/12/2026: fechamento às 8h (dia anterior) e parcial às 21h, com lead novo × +24h, médico, cohort e acumulado no final."""
    from collections import Counter
    from datetime import date, datetime, timezone
    from celeste.jobs import fechamento_celeste as fc
    assert fc.dia_e_tipo(datetime(2026, 12, 17, 11, 0, tzinfo=timezone.utc)) == (date(2026, 12, 16), True)    # 8h em SP
    assert fc.dia_e_tipo(datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)) == (date(2026, 12, 17), False)    # 21h em SP
    d = date(2026, 12, 16)
    cel = [{"id": 1, "dia": d, "lead_novo": True, "proc": 5}, {"id": 2, "dia": d, "lead_novo": True, "proc": 264},
           {"id": 3, "dia": d, "lead_novo": False, "proc": None}, {"id": 4, "dia": d, "lead_novo": False, "proc": 264},
           {"id": 5, "dia": date(2026, 12, 2), "lead_novo": False, "proc": 5}, {"id": 6, "dia": date(2026, 11, 30), "lead_novo": True, "proc": 5}]
    txt = fc.montar(d, True, datetime(2026, 12, 17, 11, 0, tzinfo=timezone.utc), cel, {3: "Luciana"}, 24, 17, Counter())
    assert txt.splitlines()[:6] == ["Fechamento dia anterior (16/12/2026):", "Total de Agendamentos Celeste: 4",
                                    "Sendo, 2 de Leads Novos e 2 Leads +24h", "Dra. Luciana: 2 | Dr. Lucas: 2", "----", "Leads Novos Recebidos: 24"]
    assert "Agendamentos: 2 (Dra. Luciana 1 | Dr. Lucas 1)" in txt and "Cohort: 8,3% (2 agendados / 24 novos leads)" in txt
    assert "Encaminhados a recepção: 0" in txt and "Motivos" not in txt
    assert txt.splitlines()[-3:] == ["Acumulado Dezembro Celeste: 5", "Sendo, 2 de Leads Novos e 3 Leads +24h", "Dra. Luciana: 3 | Dr. Lucas: 2"]
    txt = fc.montar(d, False, datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc), cel, {3: "Luciana"}, 0, 0, Counter({"pediu_pessoa": 2}))
    assert txt.startswith("Parcial do dia (16/12/2026, até 21h00):") and txt.count("----") == 3 and "Encaminhados a recepção: 2" in txt and "Cohort: —" in txt

def test_resumo_agendamentos_pela_regra_do_bi():
    """17/12/2026: formato fixado pelo usuário; números pela gold (regra do BI)."""
    from datetime import date
    from celeste.jobs import agendamentos_bi as ab
    txt = ab.montar(date(2026, 12, 17), {"leads": 54, "total": 16, "celeste": 11, "celeste_novos": 4},
                    {"05du": 0.231746, "10du": 0.190209, "20du": 0.184133, "Mês Atual": 0.201123, "30du": 0.17})
    assert txt == "\n".join(["Agendamentos | 17 Dez", "Leads Novos: 54", "Total de Agendamentos: 16 (Marc. Fluxo: 29,6%)",
                             "Total de Agendamentos Celeste: 11 (Marc. Fluxo: 20,4%)", "Agendamentos Leads Novos Celeste: 4 (Cohort D0: 7,4%)",
                             "", "Marcação Fluxo:", "Hoje: 29,6%", "05du: 23,2%", "10du: 19,0%", "20du: 18,4%", "Mês atual: 20,1%"])


def test_resumo_agendamentos_dia_anterior_de_madrugada():
    """18/12/2026: resumo às 2h e às 6h com o dia anterior."""
    from datetime import date, datetime, timezone
    from celeste.jobs import agendamentos_bi as ab
    assert ab.dia_do_resumo(datetime(2026, 12, 19, 5, 0, tzinfo=timezone.utc)) == date(2026, 12, 18)   # 02h BRT
    assert ab.dia_do_resumo(datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)) == date(2026, 12, 18)   # 06h BRT
    assert ab.dia_do_resumo(datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)) == date(2026, 12, 18)  # 20h30 BRT


def test_agenda_horarios_linhas_livres_e_agendados():
    from datetime import date, datetime, timezone
    from celeste.jobs import agenda_horarios as ah
    dias = [date(2027, 1, 11), date(2027, 1, 12)]
    livres = {("dra_luciana", "2027-01-11"): ["14:00:00"], ("dr_lucas", "2027-01-12"): ["16:00:00", "17:00:00"],
              ("dr_lucas", "2026-12-22"): ["10:00:00"]}   # fora dos dias (recesso) -> ignorado
    agend = {"dra_luciana": [
        {"id": 1, "idPcte": 9, "data": "2027-01-11", "hora": "12:00:00", "idProcedimento": 5, "status": 3, "marcadopor": "Celeste Maria", "marcacao": "2026-12-10 10:00:00", "deletado": 0},
        {"id": 2, "idPcte": 8, "data": "2027-01-11", "hora": "13:00:00", "idProcedimento": 7, "status": -2, "marcadopor": "X", "marcacao": None, "deletado": 0},
        {"id": 3, "idPcte": 7, "data": "2027-01-11", "hora": "15:00:00", "idProcedimento": 5, "status": 0, "deletado": 1}],
        "dr_lucas": []}
    nomes = {5: "PC - CONSULTA DRA. LUCIANA", 7: "PC - RETORNO 3 MESES"}
    linhas = ah.montar_linhas(livres, agend, nomes, {"dra_luciana": 1, "dr_lucas": 36}, dias, datetime(2026, 12, 18, tzinfo=timezone.utc))
    assert len(linhas) == 5
    ag = [l for l in linhas if l["situacao"] == "Agendado"]
    assert {(l["id_agendamento"], l["tipo"], l["status_descricao"], l["ocupa_horario"]) for l in ag} == {(1, "Consulta", "Confirmado", True), (2, "Retorno", "Desmarcado", False)}
    assert ag[0]["marcacao"] == "2026-12-10T10:00:00" and ag[0]["profissional"] == "Dra. Luciana"
    lv = [l for l in linhas if l["situacao"] == "Livre"]
    assert sorted((l["profissional"], l["hora"]) for l in lv) == [("Dr. Lucas", "16:00"), ("Dr. Lucas", "17:00"), ("Dra. Luciana", "14:00")]
    assert all(l["status"] is None and not l["ocupa_horario"] for l in lv)


def test_agenda_horarios_recesso_vem_do_parametros():
    from datetime import date
    from celeste.jobs import agenda_horarios as ah
    assert ah.recesso() == (date(2026, 12, 19), date(2027, 1, 10))
