# -*- coding: utf-8 -*-
"""Correções de 21/12/2026 (revisão das conversas de 19 a 21/12)."""
from datetime import date, datetime, timedelta, timezone

from celeste.jobs import lembretes, passagem
from celeste.orquestrador import lembretes_texto, motor, silencio

AGORA = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)


def _etapa(texto, **extra):
    return lembretes_texto.etapa({"ultima": {"direcao": "celeste", "texto": texto}, **extra})


def test_lembrete_do_cadastro_so_quando_ha_reserva():
    assert _etapa("Me passa o seu CPF, por gentileza, que eu localizo o seu cadastro aqui.") != "cadastro"
    assert _etapa("O horário das 17h acabou de ser reservado por outro paciente enquanto eu concluía o seu cadastro. Tenho na quinta, "
                  "21/01, às 15h, ou na terça, 26/01, às 13h. Qual dos dois fica melhor para você?", horarios_oferecidos=[1]) == "horarios"
    assert _etapa("Perfeito! Para eu reservar a terça, 26/01, às 13h, me informa o seu nome completo e o seu CPF, por gentileza?") == "cadastro"
    assert _etapa("Agora me passa o seu nome completo, sem abreviações, por gentileza?", horarios_oferecidos=[1]) == "cadastro"


def test_endereco_da_clinica_corrigido():
    assert motor.corrigir_endereco("Av. República do Língano, 886, Moema") == "Av. República do Líbano, 886, Moema"
    assert motor.corrigir_endereco("Avenida República do Líbano, 886") == "Avenida República do Líbano, 886"


def test_resposta_automatica():
    auto = "Olá, Fulana Advocacia agradece seu contato. Por favor, deixe seu nome e assunto. Em breve será atendido."
    assert silencio.e_resposta_automatica(auto)
    assert silencio.e_resposta_automatica("Agradecemos sua mensagem. Não estamos disponíveis no momento, mas entraremos em contato assim que possível.")
    assert not silencio.e_resposta_automatica("Oi, agradeço o contato mas não tenho interesse")
    assert not silencio.e_resposta_automatica("Qual o horário de atendimento de vocês?")
    tpl = {"direcao": "template", "tipo": "template", "texto": "Olá"}
    lead = lambda t: {"direcao": "lead", "tipo": "text", "texto": t}
    assert silencio.so_respostas_automaticas([tpl, lead(auto)]) == (True, False)
    assert silencio.so_respostas_automaticas([lead("Quero marcar uma consulta"), tpl, lead(auto)]) == (True, True)
    assert silencio.so_respostas_automaticas([tpl, lead(auto), lead("oi, sou eu")]) == (False, False)


def test_pendente_clinica_fica_fora_dos_lembretes():
    conv = {"frente": "leads_perdidos", "aberta": True, "modo": "ia", "status": "Em conversa", "pendente_clinica": True,
            "ultima": {"direcao": "celeste", "em": AGORA - timedelta(hours=3), "texto": "Vou confirmar com a equipe"},
            "ultima_msg_lead_em": AGORA - timedelta(hours=3), "janela_24h_ate": AGORA + timedelta(hours=20)}
    ok, motivo = lembretes.elegivel(conv, AGORA)
    assert not ok and motivo == "pendente da clínica"


def test_retorno_combinado_com_a_recepcao():
    tri = passagem._parse_triagem('{"assumir": true, "motivo": "retorno_combinado", "retorno_em": "2027-01-05", "resumo": "x", "pendencia": "y"}')
    assert tri["assumir"] is False and tri["retorno_em"] == "2027-01-05"
    assert passagem.data_do_retorno(tri, date(2026, 12, 21)) == date(2027, 1, 11)     # dentro do recesso: vai para o dia da volta
    assert passagem.data_do_retorno({**tri, "retorno_em": "2027-02-01"}, date(2026, 12, 21)) == date(2027, 2, 1)
    assert passagem.data_do_retorno({**tri, "retorno_em": "2026-12-01"}, date(2026, 12, 21)) is None
    sem_data = passagem._parse_triagem('{"assumir": false, "motivo": "retorno_combinado", "retorno_em": null}')
    assert sem_data["assumir"] is True and sem_data["motivo"] == "lead_em_aberto"


def test_consulta_desmarcada_pelo_paciente_vai_para_a_equipe_de_canceladas():
    from unittest.mock import MagicMock
    from celeste.ferramentas import canal
    from celeste.orquestrador import ferramentas_ia
    pedido = {"id_agendamento": 1, "motivo_do_lead": "imprevisto", "solucao_oferecida": "remarcar sexta 10h", "lead_confirmou_apos_solucao": True}

    def _rodar(conv):
        ts = MagicMock()
        ctx = ferramentas_ia.Contexto(conv, "5511999990000", ts, lambda cep: {}, lambda c: "w", lambda m, r: None, lambda campos: conv.update(campos))
        saida, erro = ferramentas_ia.executar("cancelar", dict(pedido), ctx)
        assert not erro and ts.cancelar.called
        return ctx
    mz = {"id": "c1", "canal": "mktzap", "status": "Agendado", "aberta": True}
    ctx = _rodar(mz)
    assert mz["status"] == "Encaminhado à recepção" and mz["motivo_encaminhamento"] == "consulta_desmarcada" and mz["aberta"] is False and ctx.encerrar
    assert canal.setor_da_passagem("consulta_desmarcada") == 38306
    antigo = {"id": "c2", "canal": "meta", "status": "Agendado", "aberta": True}   # número antigo: sem caixinha, segue como antes
    ctx = _rodar(antigo)
    assert antigo["status"] == "Irá nos retornar" and not ctx.encerrar


def test_duvida_repetida_nao_empilha():
    from celeste.orquestrador.ferramentas_ia import juntar_duvida
    a = "Lead Joana Sousa é médica e quer trabalhar com tricologia na clínica. Pediu um contato para falar sobre vagas e captação de profissionais."
    b = "Lead Joana Ferreira Silva Sousa (médica, já com consulta marcada) pediu o contato do setor responsável pela captação de profissionais, quer trabalhar com tricologia na clínica."
    assert juntar_duvida([a], b) == [b]
    c = "Paciente perguntou se pode levar acompanhante menor de idade no dia do procedimento."
    assert juntar_duvida([a], c) == [a, c]
    assert juntar_duvida([a, a, c], b) == [b, c]


def test_digitando_vai_junto_do_lida():
    from unittest.mock import MagicMock
    from celeste.ferramentas import meta
    m = meta.Meta(session=MagicMock(), phone_id="123")
    m._post = MagicMock(return_value={})
    m.mostrar_digitando("wamid.X")
    corpo = m._post.call_args[0][1]
    assert corpo["status"] == "read" and corpo["message_id"] == "wamid.X" and corpo["typing_indicator"] == {"type": "text"}


def test_relatorio_interno_terceira_pessoa():
    """22/12/2026 (final 1976): relatório em terceira pessoa depois da ferramenta foi para a lead."""
    from celeste.orquestrador import saneamento
    rel = ('Anotei. Vou chamar a Helena na segunda, 18/01/2027, o primeiro dia útil depois do dia 15, que foi a data que ela pediu.\n\n'
           'O status ficou como "Vamos retornar na data solicitada", então ela não recebe outros lembretes até lá.')
    assert saneamento.e_relatorio_interno(rel)
    assert saneamento.e_relatorio_interno("Vou chamar a Helena na segunda.", "Helena Souza")
    for ok in ("Anotado! Te chamo depois do dia 15/01 para vermos o horário com calma.", "Combinado, Helena! Boa viagem e boas festas 💛",
               "Qual o status do seu tratamento hoje?", "A consulta é com a Dra. Luciana."):
        assert not saneamento.e_relatorio_interno(ok, "Helena Souza"), ok
    assert saneamento.e_relatorio_interno("Respondi à Beatriz com um balão curto, sem insistir.", "BEATRIZ ( Loja Exemplo )")
    assert not saneamento.e_relatorio_interno("O assunto é a solicitação de consulta da Camila na clínica.", "Camila Prado")
    assert not saneamento.e_relatorio_interno("A consulta com a Dra. Luciana Passoni é R$ 1.200,00.", "Dra Fulana")
