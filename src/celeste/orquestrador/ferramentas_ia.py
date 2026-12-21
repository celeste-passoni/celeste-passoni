# -*- coding: utf-8 -*-
"""Ferramentas que a Celeste pode chamar (schemas estritos) e sua execução.

Os guarda-corpos moram aqui e no cliente TI Saúde, não no prompt.
"""
from __future__ import annotations

import json
import re
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from celeste.comum import cadastro_minimo, config
from celeste.ferramentas import tisaude as ts

log = logging.getLogger(__name__)

FERRAMENTAS: list[dict] = [
    {"name": "buscar_paciente", "description": "Procura o lead no TI Saúde pelo CPF (identificação exata) ou, sem CPF, pelo nome completo entre os cadastros deste telefone. Use sempre que o lead disser que já tem cadastro ou informar o CPF, inclusive quando o contexto disser que o número está no cadastro de outra pessoa: o CPF decide quem é. A busca só pelo telefone já foi feita pelo sistema.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "cpf": {"type": "string", "description": "CPF informado pelo lead (11 dígitos, com ou sem pontuação); vazio se não informou"},
         "nome_completo": {"type": "string", "description": "nome completo informado pelo lead, para desempatar quando o telefone tem vários cadastros; vazio se não tiver"}},
         "required": ["cpf", "nome_completo"], "additionalProperties": False}},
    {"name": "criar_paciente", "description": "Cria o cadastro do paciente no TI Saúde; nunca para quem já existe. No cadastro simplificado (contexto do lead), basta nome completo e CPF e/ou passaporte; os outros campos vão vazios. Celular: paciente que está falando = o deste WhatsApp (não peça); consulta de OUTRA pessoa (amiga, marido, filha adulta) = o celular DELA, pedido junto com o nome e o CPF.",
     "strict": False, "input_schema": {"type": "object", "properties": {   # 10/12/2026: sem strict (celular e passaporte novos; o limite de gramática da API estourou com a 18ª ferramenta strict)
         "nome": {"type": "string"}, "cpf": {"type": "string"},
         "celular": {"type": "string", "description": "vazio (= o celular deste WhatsApp) quando o paciente é quem está falando. Consulta de OUTRA pessoa (12/12/2026): o celular DELA com DDD, que você pede junto com o nome completo e o CPF; se o lead disser que ela não tem celular próprio ou usa este mesmo WhatsApp, passe 'mesmo'"},
         "passaporte": {"type": "string", "description": "número do passaporte, só para estrangeiro (sem CPF ou além dele); senão vazio"}, "nascimento": {"type": "string", "description": "dd/mm/AAAA"},
         "sexo": {"type": "string", "enum": ["Masculino", "Feminino"]}, "email": {"type": "string"},
         "como_conheceu": {"type": "string", "description": "valor do sistema para 'Encaminhado por' (ex.: CAMPANHA DE MENSAGENS, INSTAGRAM DRA. LUCIANA, GOOGLE)"},
         "cep": {"type": "string"}, "numero": {"type": "string"}, "complemento": {"type": "string"},
         "responsavel": {"type": "string", "description": "nome do responsável se menor de idade; senão vazio"},
         "parentesco_responsavel": {"type": "string", "description": "Mãe, Pai, Irmão, Irmã, Tio, Tia, Padrinho, Madrinha, Primo, Prima, Outro ou vazio"},
         "cpf_responsavel": {"type": "string"},
         "dados_genericos": {"type": "boolean", "description": "true SÓ quando o lead, depois de você insistir UMA vez, manteve que não quer passar os dados. O sistema preenche e-mail, encaminhado por e endereço com os genéricos da clínica e deixa o CPF e a data de nascimento em branco; você informa só nome completo e sexo (deduza pelo nome)."}},
         "required": ["nome", "cpf", "celular", "passaporte", "nascimento", "sexo", "email", "como_conheceu", "cep", "numero", "complemento", "responsavel", "parentesco_responsavel", "cpf_responsavel", "dados_genericos"],
         "additionalProperties": False}},
    {"name": "atualizar_cadastro", "description": "Atualiza dados cadastrais do paciente já identificado nesta conversa, a pedido dele: CPF, e-mail, celular, data de nascimento, sexo, endereço por CEP/número/complemento, como conheceu, responsável. Nome o TI Saúde não deixa alterar pela API: se o lead pedir, registre com sinalizar_revisao para a recepção corrigir e siga normalmente. Deixe vazios os campos que não mudam.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "cpf": {"type": "string", "description": "novo CPF (11 dígitos); vazio se não muda"},
         "email": {"type": "string"}, "celular": {"type": "string", "description": "novo celular com DDD; vazio se não muda"},
         "nascimento": {"type": "string", "description": "dd/mm/AAAA; vazio se não muda"},
         "sexo": {"type": "string", "enum": ["Masculino", "Feminino", ""]},
         "cep": {"type": "string", "description": "novo CEP (o endereço é preenchido pelo sistema); vazio se não muda"},
         "numero": {"type": "string", "description": "número da residência; obrigatório se o CEP mudou"},
         "complemento": {"type": "string"},
         "como_conheceu": {"type": "string", "description": "valor do sistema para 'Encaminhado por'; vazio se não muda"},
         "responsavel": {"type": "string"}, "parentesco_responsavel": {"type": "string"}, "cpf_responsavel": {"type": "string"}},
         "required": ["cpf", "email", "celular", "nascimento", "sexo", "cep", "numero", "complemento", "como_conheceu", "responsavel", "parentesco_responsavel", "cpf_responsavel"],
         "additionalProperties": False}},
    {"name": "buscar_horarios", "description": "Devolve ATÉ 2 horários LIVRES de consulta (3 quando a consulta do lead foi cancelada pela clínica). profissional: 'dra_luciana' ou 'dr_lucas' quando o lead ESCOLHEU o médico; 'prioridade' quando ele não falou em médico (regra da clínica, 04/11/2026): a busca olha a Dra. Luciana no dia e, só se ela não tiver vaga nesse dia, o Dr. Lucas no mesmo dia; se o dia render menos de 2 opções, completa com o dia seguinte que atende, com a mesma prioridade. Cada horário devolvido traz o profissional: ofereça com o nome dele e agende com ele. Se o lead pediu um dia da semana e/ou uma hora ('só consigo sexta', 'às 17h'), passe dia_semana e/ou hora: a busca olha até 60 dias e devolve as PRÓXIMAS datas que atendem ao pedido, mesmo que semanas à frente (só esse dia da semana, nunca outro); só diga que 'não tem' esse dia/hora se pedido_sem_vaga vier true. Chame assim que souber qual dia da semana fica melhor para o lead; não pergunte com quem ele prefere. Uma chamada por resposta. Ofereça só os horários devolvidos.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "profissional": {"type": "string", "enum": ["dra_luciana", "dr_lucas", "prioridade"], "description": "o médico que o lead escolheu; 'prioridade' se ele não escolheu (Dra. Luciana primeiro, Dr. Lucas se ela não tem vaga no dia)"},
         "a_partir_de": {"type": "string", "description": "AAAA-MM-DD ou vazio para a partir de hoje"},
         "dias": {"type": "integer", "description": "quantos dias à frente (1 a 60)"},
         "dia_semana": {"type": "string", "enum": ["", "segunda", "terca", "quarta", "quinta", "sexta", "sabado"], "description": "dia da semana pedido pelo lead, ou vazio"},
         "hora": {"type": "string", "description": "hora pedida pelo lead, HH:MM ('17:00'), ou vazio"}},
         "required": ["profissional", "a_partir_de", "dias", "dia_semana", "hora"], "additionalProperties": False}},
    {"name": "agendar_consulta", "description": "Agenda a Consulta no TI Saúde em um horário que veio de buscar_horarios. Exige o id do paciente (de buscar_paciente ou criar_paciente).",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "id_paciente": {"type": "integer"}, "profissional": {"type": "string", "enum": ["dra_luciana", "dr_lucas"]},
         "data": {"type": "string", "description": "AAAA-MM-DD"}, "hora": {"type": "string", "description": "HH:MM"}},
         "required": ["id_paciente", "profissional", "data", "hora"], "additionalProperties": False}},
    {"name": "consultar_agendamento", "description": "Lê no TI Saúde o estado REAL da consulta agendada nesta conversa (data, hora, profissional, status). Chame SEMPRE que o lead falar da consulta marcada (quando é, confirmar, trocar, desmarcar, 'está marcada?') ANTES de responder. Nunca afirme nada sobre o agendamento sem esta consulta.",
     "strict": True, "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"name": "reagendar", "description": "Muda data/hora de uma consulta que a Celeste agendou. O novo horário deve vir de buscar_horarios.",
     "strict": True, "input_schema": {"type": "object", "properties": {"id_agendamento": {"type": "integer"}, "data": {"type": "string"}, "hora": {"type": "string"}},
                                      "required": ["id_agendamento", "data", "hora"], "additionalProperties": False}},
    {"name": "cancelar", "description": "Desmarca uma consulta que a Celeste agendou. SÓ pode ser chamada depois de UMA tentativa: você ofereceu uma alternativa (remarcar, Dr. Lucas, esclarecer a dúvida) em uma mensagem e o lead respondeu que quer cancelar mesmo assim. Nunca uma segunda tentativa. Chamar antes da alternativa devolve erro.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "id_agendamento": {"type": "integer"},
         "motivo_do_lead": {"type": "string", "description": "o motivo que o LEAD disse, com as palavras dele (ex.: 'vai viajar na data', 'achou caro'); vazio se ele não disse"},
         "solucao_oferecida": {"type": "string", "description": "o que você ofereceu para resolver o motivo (ex.: 'remarcar para sexta 10h ou 15h')"},
         "lead_confirmou_apos_solucao": {"type": "boolean", "description": "true só se o lead, DEPOIS de ouvir a solução, repetiu que quer cancelar"}},
         "required": ["id_agendamento", "motivo_do_lead", "solucao_oferecida", "lead_confirmou_apos_solucao"], "additionalProperties": False}},
    {"name": "encaminhar_recepcao", "description": "Encerra a conversa encaminhando o lead à equipe humana (só nos motivos permitidos). pediu_comercial = o lead pediu para falar com o comercial (vai para o setor Comercial - Closer); receitas_medicas = o lead pediu receita ou para falar com Receitas Médicas (vai para o setor Receitas médicas). compra_produtos = o lead quer comprar produtos da clínica (hair booster, tônica, pré-shampoo, home care etc.; vai para a recepção). Avisa a equipe pelo WhatsApp com um resumo. O motivo paciente_em_tratamento só vale com o cadastro CONFIRMADO no TI Saúde (pelo contexto ou por buscar_paciente com o CPF): a palavra do lead não basta; chamar antes de confirmar devolve erro.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "motivo": {"type": "string", "enum": ["paciente_em_tratamento", "assunto_clinico", "reclamacao_reembolso", "pediu_pessoa", "pediu_comercial", "receitas_medicas", "compra_produtos"]},
         "resumo": {"type": "string", "description": "3 linhas para a recepção: quem é, o que quer, o que já foi dito"},
         "cpf_pedido_e_nao_informado": {"type": "boolean", "description": "true só se você JÁ pediu o CPF para confirmar o cadastro e o lead respondeu que não sabe ou não quis informar; nos demais casos, false"}},
         "required": ["motivo", "resumo", "cpf_pedido_e_nao_informado"], "additionalProperties": False}},
    {"name": "registrar_opt_out", "description": "Marca que o lead não quer mais receber mensagens. Encerra a conversa.",
     "strict": True, "input_schema": {"type": "object", "properties": {"motivo": {"type": "string"}}, "required": ["motivo"], "additionalProperties": False}},
    {"name": "enviar_video", "description": "Envia um dos vídeos da clínica ao lead (uma vez por conversa cada). Quando o lead pede resultados/casos/antes e depois, o vídeo vem ANTES da foto: resultado_alopecia_androgenetica, depois resultado_androgenetica_masculina, depois caso_bruna_1_primeira_consulta + caso_bruna_2_resultado; transplante → resultado_transplante_capilar. Um por pedido; mais só se ele pedir.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "video": {"type": "string", "enum": list(config.parametros()["videos"].keys())},   # catálogo = bloco `videos` do YAML
         "reenviar": {"type": "boolean", "description": "true só quando o lead CONFIRMOU que quer receber de novo um vídeo já enviado"}},
         "required": ["video", "reenviar"], "additionalProperties": False}},
    {"name": "enviar_antes_e_depois", "description": "Envia ao lead UMA foto real de antes e depois de um caso daquela doença tratado na clínica (com legenda e aviso de que resultados variam). Resultado é VÍDEO primeiro (enviar_video) quando o lead pede resultados em geral; a foto entra se ele pediu FOTO explicitamente, se a doença não tem vídeo de resultado (areata, seborreica, fibrosante, psoríase etc.), se ele quer saber mais sobre os tratamentos para a doença dele, ou quando você ia oferecer (09/12/2026: NÃO pergunte 'quer ver?', mande). 06/11/2026: quando o lead NOMEIA a doença dele, a ordem é vídeo de resultado (enviar_video) → imagem de referência (enviar_imagem_referencia) → esta foto; ela só vai direto se a doença não tem vídeo nem imagem de referência, ou se ele pedir mais/pedir FOTO. Se ele só descreve sintomas sem nomear a doença, NÃO deduza a doença (seria diagnóstico): nada de foto. Fora da lista, só texto. Se ele pedir mais, chame de novo e sai a próxima foto. A foto sai logo depois do seu PRIMEIRO balão e o resto da sua resposta vem depois dela; não diga que já enviou.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "doenca": {"type": "string", "enum": ["dermatite_seborreica", "psoriase_couro_cabeludo", "alopecia_areata", "alopecia_fibrosante_frontal",
                                                "lupus_couro_cabeludo", "alopecia_por_tracao", "foliculite_decalvante", "foliculite_dissecante",
                                                "liquen_plano_pilar", "alopecia_androgenetica_masculina", "alopecia_androgenetica_feminina",
                                                "efluvio_anageno", "tricotilomania", "disturbios_da_haste", "efluvio_telogeno"]}},
         "required": ["doenca"], "additionalProperties": False}},
    {"name": "enviar_antes_e_depois_tratamento", "description": "Envia UMA foto real de antes e depois de um TRATAMENTO/tecnologia da clínica (com legenda dizendo que o tratamento é definido na consulta). Resultado é VÍDEO primeiro (enviar_video com resultado_alopecia_androgenetica etc.): use esta foto só se o lead pediu FOTO explicitamente ou citou um tratamento pelo nome. 'geral' só quando ele pediu FOTO sem dizer de quê. Quando o lead pede para ver fotos/resultados ou pergunta sobre os tratamentos/procedimentos, responda em texto e já mande a foto (09/12/2026: NÃO pergunte 'quer ver um antes e depois?', mande). Nunca para sugerir tratamento ao caso dele. Se ele pedir mais, chame de novo e sai a próxima. 17/12/2026: pediu FOTOS (plural, 'mais fotos', 'algumas fotos') ou REFERÊNCIAS = chame 2 ou 3 vezes na mesma resposta (sai uma foto diferente a cada chamada) e mande também enviar_video antonella_tosti. A foto sai logo depois do seu PRIMEIRO balão e o resto da resposta vem depois dela.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "tratamento": {"type": "string", "enum": list(config.parametros()["antes_e_depois_tratamentos"]["tratamentos"].keys()) + ["geral"]}},
         "required": ["tratamento"], "additionalProperties": False}},
    {"name": "enviar_imagem_referencia", "description": "Envia ao lead UMA imagem de referência (ilustração de como a doença costuma aparecer; NÃO é paciente nem antes e depois) com várias condições lado a lado, para ele comparar. Use quando o lead NOMEIA a doença ou o diagnóstico dele (ou de alguém da família) e ela NÃO tem vídeo de resultado (androgenética → vídeo primeiro; transplante → vídeo). Nunca deduza a doença a partir de sintomas. Para as 6 doenças comuns há versão masculina e feminina: informe o sexo do lead (deduza pelo nome; na dúvida, feminino). A resposta diz a posição da doença na imagem: no balão seguinte aponte a posição e pergunte se se parece com o caso dele; a resposta dele nunca vira diagnóstico. Uma imagem por conversa cada; a imagem sai logo depois do seu PRIMEIRO balão. Nunca junto com vídeo ou foto na mesma resposta.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "doenca": {"type": "string", "enum": list(config.parametros()["imagens_referencia"]["doencas"].keys())},
         "sexo": {"type": "string", "enum": ["masculino", "feminino"], "description": "sexo do lead, deduzido pelo nome; na dúvida, feminino"}},
         "required": ["doenca", "sexo"], "additionalProperties": False}},
    {"name": "sinalizar_revisao", "description": "Marca a conversa para a equipe revisar quando o lead perguntou algo que NÃO está na base de conhecimento (você não inventa a resposta). Registre a dúvida exata.",
     "strict": True, "input_schema": {"type": "object", "properties": {"duvida": {"type": "string", "description": "a pergunta do lead que ficou sem resposta na base"}},
                                      "required": ["duvida"], "additionalProperties": False}},
    {"name": "registrar_nome", "description": "Registra como o lead se chama quando o nome do cadastro não é o dele (nome de empresa, de outra pessoa) e ele disse o próprio nome ('Valter', 'pode me chamar de Ju'). As mensagens automáticas do sistema passam a usar esse nome. Uma vez, assim que ele disser; não use para o nome que já está no cadastro.",
     "strict": True, "input_schema": {"type": "object", "properties": {"nome": {"type": "string", "description": "primeiro nome, como o lead quer ser chamado"}},
                                      "required": ["nome"], "additionalProperties": False}},
    {"name": "registrar_indicacao", "description": "Anota o contato de OUTRA pessoa que vai chamar a clínica sozinha (08/12/2026): o lead disse que vai passar o seu contato para a filha, o marido, a mãe etc. agendar, e te passou o nome e o WhatsApp dela. Quando essa pessoa escrever, a conversa dela cai direto com você, com este resumo. Chame UMA vez, assim que o lead passar o número. Você NUNCA escreve primeiro para esse número.",
     # 08/12/2026: SEM strict. Com esta ferramenta strict, a gramática das ferramentas passou do limite da API ("compiled grammar is
     # too large") e toda resposta da Celeste deu erro 400 por 13 minutos (revisão 00180). Teste: test_no_maximo_..._strict
     "input_schema": {"type": "object", "properties": {
         "nome": {"type": "string", "description": "nome da pessoa indicada, como o lead disse"},
         "whatsapp": {"type": "string", "description": "WhatsApp dela com DDD, como o lead passou"},
         "relacao": {"type": "string", "description": "quem ela é para o lead: filha, filho, marido, esposa, mãe, amiga..."},
         "resumo": {"type": "string", "description": "o caso em 2 a 4 frases, com o que o lead contou: queixa, há quanto tempo, tratamentos e médicos anteriores, cidade/dificuldade de vir, o que já foi informado (valores, modalidades) e o que ficou combinado"}},
         "required": ["nome", "whatsapp", "relacao", "resumo"], "additionalProperties": False}},
    {"name": "atualizar_status", "description": "Registra o resultado da conversa quando ela chega a um desfecho sem agendamento (ex.: Irá nos retornar, Achou caro). 'Não é lead' (07/11/2026): o contato não é paciente nem interessado em consulta (empresa oferecendo produto ou serviço, fornecedor, parceria, candidato a vaga, cobrança, número errado/engano): responda uma vez com educação e chame com este status na MESMA resposta; a conversa é encerrada e ele sai dos lembretes e da esteira. 'Está em outra clínica' (16/11/2026): o lead recusou dizendo que já trata com outro profissional/clínica ou que já fez o tratamento: agradeça em UM balão, sem oferta nem argumento, e chame com este status na MESMA resposta; ele sai dos lembretes. 'Consulta já agendada' (10/12/2026): o lead disse que a consulta (dele ou da pessoa da família de quem vocês falavam) JÁ está marcada na clínica ('ela já agendou', 'já marquei', 'resolvido, já marcou'): responda em UM balão curto de agradecimento, sem pergunta e sem oferta, e chame com este status na MESMA resposta; a conversa é encerrada, o atendimento é finalizado no MarketZap e ele sai dos lembretes e da esteira.",
     "strict": True, "input_schema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["Irá nos retornar", "Vamos retornar na data solicitada", "Achou caro", "Quer pelo convênio",
                                                "Mora em outro Estado", "Mora em outro País", "Está em outra clínica", "Receiteiro", "Não é lead",
                                                "Consulta já agendada"]},
         "data_retorno": {"type": "string", "description": "AAAA-MM-DD se o lead pediu uma data; AAAA-MM-DDTHH:MM (hora de São Paulo) se ele pediu uma hora ('me chama às 11h30'); senão vazio"}},
         "required": ["status", "data_retorno"], "additionalProperties": False}},
]


import re as _re_duvida
def _palavras_duvida(texto: str) -> set:
    return {w for w in _re_duvida.findall(r"[a-zà-ú0-9]{4,}", (texto or "").lower())}


def juntar_duvida(pendentes: list, nova: str) -> list:
    """21/12/2026: a mesma dúvida era anotada de novo a cada vez que o lead voltava ao assunto (8 linhas iguais no painel).
    Se a nova repete uma já registrada (metade das palavras em comum), ela SUBSTITUI a antiga; dúvida diferente entra como nova linha."""
    pn = _palavras_duvida(nova)
    saida, trocou = [], False
    for d in pendentes:
        pd = _palavras_duvida(d)
        igual = bool(pn and pd) and len(pn & pd) / min(len(pn), len(pd)) >= 0.5
        if igual:
            if not trocou:
                saida.append(nova)
                trocou = True
        else:
            saida.append(d)
    return saida if trocou else saida + [nova]


def proxima_foto(bloco: dict, slug: str, enviadas: list, geral: list | None = None):
    """(slug, arquivo) da próxima foto ainda não enviada; 'geral' percorre os tratamentos da lista `geral`. None se acabou."""
    ordem = list(geral or []) if slug == "geral" else [slug]
    for s in ordem:
        for a in (bloco.get(s) or {}).get("arquivos", []):
            if a not in enviadas:
                return s, a
    return None


_DIAS_SEMANA = {"segunda": 0, "terca": 1, "terça": 1, "quarta": 2, "quinta": 3, "sexta": 4, "sabado": 5, "sábado": 5, "domingo": 6}


def normalizar_hora(h: str) -> str:
    """'17', '17h', '17:00', '17h30' → '17:00' / '17:30'; vazio se não for hora."""
    m = re.match(r"^\s*(\d{1,2})\s*(?:[:h]\s*(\d{2}))?\s*(?:h)?\s*$", str(h or ""))
    if not m or int(m.group(1)) > 23:
        return ""
    return f"{int(m.group(1)):02d}:{m.group(2) or '00'}"


def filtrar_por_pedido(livres: list, dia_semana: str = "", hora: str = "") -> list:
    """04/11/2026 (caso de uma lead que só podia sexta às 17h): só os horários que atendem ao dia da semana e/ou à hora pedidos,
    em ordem. Antes a ferramenta devolvia os 2 primeiros do dia e a Celeste dizia 'às 17h não tem' quando o 17h existia."""
    wd = _DIAS_SEMANA.get((dia_semana or "").strip().lower())
    hh = normalizar_hora(hora)
    out = []
    for h in livres:
        if wd is not None and date.fromisoformat(h["data"]).weekday() != wd:
            continue
        if hh and str(h["hora"])[:5] != hh:
            continue
        out.append(h)
    return out


def selecionar_opcoes(livres: list, n: int = 2) -> list:
    """Até n horários para oferecer (22/10/2026, pedido da clínica): os n primeiros do primeiro dia com vaga; se esse dia
    tiver menos que n, completa em ordem com os dias seguintes. Antes era 2 do 1º dia + 1 do 2º."""
    return list(livres)[:n]


PRIORIDADE = ("dra_luciana", "dr_lucas")


def selecionar_prioridade(por_profissional: list, n: int = 2) -> list:
    """04/11/2026 (decisão da clínica, caso de um lead que disse 'sexta-feira' e foi perguntado se preferia a Dra. ou o Dr.):
    quando o lead não escolheu o médico, dia a dia, a Dra. Luciana tem prioridade e o Dr. Lucas só entra num dia em que ela
    não tem vaga. Se o primeiro dia render menos de n opções, completa com o dia seguinte que atende, com a mesma prioridade.
    `por_profissional` é [(id, horarios)] na ordem de prioridade, horários já filtrados pelo pedido e em ordem de data/hora."""
    datas = sorted({h["data"] for _, hs in por_profissional for h in hs})
    out = []
    for d in datas:
        for prof, hs in por_profissional:
            do_dia = [dict(h, profissional=prof) for h in hs if h["data"] == d]
            if do_dia:
                out.extend(do_dia)
                break
        if len(out) >= n:
            break
    if n != 2 or len(out) < 2 or _turno(out[0]) != _turno(out[1]):
        return out[:n]
    # 09/12/2026 (clínica, caso final 9317): 2 opções são uma mais cedo e uma mais tarde, para o lead escolher o turno.
    # Procura o outro turno no mesmo dia da 1ª opção e, se não houver, nos 7 dias seguintes, com a mesma prioridade.
    primeira = out[0]
    limite = (date.fromisoformat(primeira["data"]) + timedelta(days=7)).isoformat()
    for d in [x for x in datas if primeira["data"] <= x <= limite]:
        for prof, hs in por_profissional:
            do_dia = [dict(h, profissional=prof) for h in hs if h["data"] == d]
            if do_dia:
                outro = next((h for h in do_dia if _turno(h) != _turno(primeira)), None)
                if outro:
                    return sorted([primeira, outro], key=lambda h: (h["data"], h["hora"]))
                break
    return out[:n]


def _turno(h: dict) -> str:
    return "cedo" if str(h.get("hora", "")) < "14:00" else "tarde"


def _consulta_do_proprio_lead(ctx: "Contexto", profissional: str, data: str, hora: str, id_paciente: int) -> dict | None:
    """18/11/2026 (caso real): o lead mandou os dados e, segundos depois, outra pergunta. A 1ª resposta agendou e foi descartada pela
    mensagem nova; a 2ª tentou agendar de novo, recebeu "horário ocupado" (ocupado pelo próprio lead) e disse que a vaga tinha sido
    tomada por outra pessoa. Se o horário já está com este paciente, a consulta existe: devolve o agendamento em vez de recusar."""
    try:
        dia = ctx.ts.agenda(profissional, date.fromisoformat(data), date.fromisoformat(data))
    except Exception:   # noqa: BLE001  (sem a agenda, segue o fluxo normal)
        return None
    h = hora if len(hora) == 8 else f"{hora}:00"
    for a in dia if isinstance(dia, list) else []:
        if not isinstance(a, dict) or str(a.get("hora")) != h or str(a.get("idPcte")) != str(id_paciente):
            continue
        if a.get("deletado") or int(a.get("status") or 0) in (-1, -2):
            continue
        return {"id": int(a["id"]), "status": int(a.get("status") or 0)}
    return None


def _sem_outra_consulta_ativa(ctx: "Contexto", id_paciente: int, data: str, hora: str) -> None:
    """18/11/2026: a conversa já tem consulta ativa deste mesmo paciente em outro horário → é troca (reagendar), não consulta nova."""
    ida = ctx.conversa.get("id_agendamento_tisaude")
    if not ida:
        return
    try:
        d = ctx.ts.detalhe_agendamento(int(ida))
    except Exception:   # noqa: BLE001
        return
    if not isinstance(d, dict) or str(d.get("idPcte")) != str(id_paciente) or d.get("deletado") or int(d.get("status") or 0) in (-1, -2):
        return
    dia, h = str(d.get("data") or "")[:10], str(d.get("hora") or "")[:5]
    if not dia or dia < date.today().isoformat() or (dia == data and h == hora[:5]):
        return
    raise ValueError(f"este paciente já tem consulta marcada em {dia} às {h} (id_agendamento {int(ida)}): para trocar de horário use reagendar; "
                     "consulta nova só para outra pessoa, com o cadastro dela")


class Contexto:
    """Estado da conversa disponível às ferramentas (injetado pelo orquestrador)."""
    def __init__(self, conversa: dict, telefone: str, tisaude: ts.TiSaude, viacep: Callable[[str], dict],
                 enviar_video: Callable[[str], str], avisar_recepcao: Callable[[str, str], None], atualizar: Callable[[dict], None],
                 enviar_imagem: "Callable[[str], str] | None" = None, gravar_indicacao: "Callable[[dict], dict] | None" = None):
        self.conversa, self.telefone, self.ts = conversa, telefone, tisaude
        self.viacep, self.enviar_video, self.avisar_recepcao, self.atualizar = viacep, enviar_video, avisar_recepcao, atualizar
        self.enviar_imagem = enviar_imagem or (lambda chave: "sem-envio-de-imagem")
        self.gravar_indicacao = gravar_indicacao
        self.encerrar = False


def _mesma_pessoa(nome_cadastro: str, nome_informado: str) -> bool:
    from celeste.ferramentas.tisaude import mesma_pessoa
    return mesma_pessoa(nome_cadastro, nome_informado)


def _outra_pessoa(conv: dict, nome: str) -> bool:
    """12/12/2026 (clínica, caso da amiga): o paciente deste cadastro NÃO é quem fala no WhatsApp (a amiga, o marido). Vale quando a
    conversa já tem o paciente principal (identidade confirmada, mesmo nome da conversa ou consulta já marcada) e o nome é de outra pessoa."""
    atual, nome_atual = conv.get("id_paciente_tisaude"), conv.get("paciente_tisaude_nome") or ""
    if not atual or _mesma_pessoa(nome_atual, nome):
        return False
    return bool(conv.get("identidade_confirmada") or conv.get("id_agendamento_tisaude") or _mesma_pessoa(nome_atual, conv.get("nome") or ""))


def _paciente_adicional(conv: dict, id_paciente: int) -> dict | None:
    """O paciente é uma das outras pessoas cadastradas nesta conversa e o principal já tem consulta: a consulta dele(a) é ADICIONAL
    (fica em `agendamentos_adicionais`, sem trocar a consulta de quem fala, que é a dos lembretes e de consultar_agendamento)."""
    if not conv.get("id_agendamento_tisaude") or str(conv.get("id_paciente_tisaude") or "") == str(id_paciente):
        return None
    return next((p for p in (conv.get("pacientes_adicionais") or []) if str(p.get("id")) == str(id_paciente)), None)


def _nome_completo_valido(nome: str) -> tuple[bool, str]:
    from celeste.ferramentas.tisaude import nome_completo_valido
    return nome_completo_valido(nome)


def _registrar_paciente(ctx: "Contexto", id_paciente: int, nome: str | None, confirmado: bool, cadastro_generico: bool | None = None) -> None:
    """27/10/2026: um cadastro por pessoa. O primeiro paciente da conversa (ou o mesmo, pelo nome) vira o principal, que é quem fala
    no WhatsApp; outra pessoa (o filho, a esposa) entra em `pacientes_adicionais`, sem trocar o principal nem o nome da conversa."""
    conv = ctx.conversa
    atual, nome_atual = conv.get("id_paciente_tisaude"), conv.get("paciente_tisaude_nome") or ""
    principal = not atual or int(atual) == int(id_paciente) or (not conv.get("identidade_confirmada") and not _mesma_pessoa(nome_atual, conv.get("nome") or ""))
    if atual and int(atual) != int(id_paciente) and (conv.get("identidade_confirmada") or _mesma_pessoa(nome_atual, conv.get("nome") or "")):
        principal = False   # o principal já está confirmado como quem fala: este é outra pessoa
    campos: dict
    if principal:
        campos = {"id_paciente_tisaude": int(id_paciente), "paciente_tisaude_nome": nome or ""}
        if confirmado:
            campos["identidade_confirmada"] = True
        if not conv.get("nome") or _mesma_pessoa(nome or "", conv.get("nome") or ""):
            campos["nome"] = nome or conv.get("nome")
    else:
        extras = [p for p in (conv.get("pacientes_adicionais") or []) if int(p.get("id") or 0) != int(id_paciente)]
        campos = {"pacientes_adicionais": extras + [{"id": int(id_paciente), "nome": nome or ""}]}
    if cadastro_generico is not None and principal:
        campos["cadastro_generico"] = cadastro_generico
    conv.update(campos)
    ctx.atualizar(campos)


def executar(nome: str, entrada: dict, ctx: Contexto) -> tuple[str, bool]:
    """Executa a ferramenta; retorna (resultado_json, is_error)."""
    try:
        r = _executar(nome, entrada, ctx)
        return json.dumps(r, ensure_ascii=False, default=str), False
    except Exception as e:  # o modelo recebe o erro e explica ao lead com naturalidade
        log.warning("ferramenta %s falhou: %s", nome, e)
        return json.dumps({"erro": str(e)}, ensure_ascii=False), True


def _executar(nome: str, e: dict, ctx: Contexto) -> Any:
    if nome == "buscar_paciente":
        cpf = re.sub(r"\D", "", e.get("cpf") or "")
        nome_c = (e.get("nome_completo") or "").strip()
        if cpf:
            if len(cpf) != 11:
                raise ValueError("CPF deve ter 11 dígitos; peça ao lead para conferir")
            p = ctx.ts.buscar_paciente(cpf=cpf)
            if not p:
                ctx.conversa["cpf_sem_cadastro"] = True   # 04/12/2026: quem disse que é paciente e não tem cadastro não vai para a recepção
                ctx.atualizar({"cpf_sem_cadastro": True})
                return {"encontrado": False, "aviso": "nenhum paciente com este CPF; confira os dígitos com o lead e, se estiverem certos, ele NÃO é paciente da clínica: não encaminhe à recepção, siga com o agendamento (pré-cadastro e criar_paciente)"}
        elif nome_c:
            p = ctx.ts.buscar_paciente(celular=ctx.telefone, nome=nome_c)
            if not p:
                return {"encontrado": False, "aviso": "não localizei com segurança pelo nome; peça o CPF ao lead e chame buscar_paciente de novo"}
        else:
            raise ValueError("informe o CPF (ou o nome completo) do lead")
        ctx.atualizar({"id_paciente_tisaude": p["id"], "paciente_tisaude_nome": p.get("nome"), "identidade_confirmada": True, "pacientes_mesmo_numero": []})
        return {"encontrado": True, "id": p["id"], "nome": p.get("nome"), "aviso": "é este o paciente; use este id para agendar"}

    if nome == "atualizar_cadastro":
        idp = ctx.conversa.get("id_paciente_tisaude")
        if not idp:
            raise ValueError("paciente ainda não identificado: localize pelo CPF (buscar_paciente) antes de alterar o cadastro")
        if ctx.conversa.get("pacientes_mesmo_numero") and not ctx.conversa.get("identidade_confirmada"):
            raise ValueError("este número tem vários cadastros: confirme a identidade pelo CPF (buscar_paciente) antes de alterar")
        mapa = {"cpf": "cpf", "email": "email", "celular": "celular", "nascimento": "nascimento", "sexo": "sexo", "como_conheceu": "indicado",
                "complemento": "apt", "numero": "n", "responsavel": "responsavel", "parentesco_responsavel": "parentesco_responsavel",
                "cpf_responsavel": "cpf_responsavel"}
        mud = {mapa[k]: str(v).strip() for k, v in e.items() if k in mapa and str(v or "").strip()}
        if str(e.get("cep") or "").strip():
            end = ctx.viacep(e["cep"])
            if not end:
                raise ValueError("CEP inválido: peça ao lead para conferir o CEP")
            if not str(e.get("numero") or "").strip():
                raise ValueError("CEP novo exige o número da residência")
            mud.update({"cep": e["cep"], **end})
        if not mud:
            raise ValueError("nenhum campo para atualizar")
        r = ctx.ts.atualizar_paciente(int(idp), mud)
        campos_conv = {"cadastro_atualizado_em": datetime.now(timezone.utc), "cadastro_campos_atualizados": sorted(mud)}
        if "nome" in mud:
            campos_conv["nome"] = mud["nome"]
        if "cpf" in mud and ctx.conversa.get("cadastro_generico"):
            campos_conv["cadastro_generico"] = False
        ctx.atualizar(campos_conv)
        return {"ok": True, "atualizado": sorted(mud), "id": r.get("id", idp), "aviso": "cadastro atualizado; confirme ao lead o que foi alterado"}

    if nome == "criar_paciente":
        ok, motivo = _nome_completo_valido(e["nome"])
        if not ok:
            raise ValueError(motivo)
        if e.get("dados_genericos"):
            g = config.parametros().get("cadastro_generico") or {}
            e = {**e, "cpf": g.get("cpf", "") or "", "nascimento": e.get("nascimento") or g.get("nascimento", ""), "email": g.get("email", ""),
                 "como_conheceu": g.get("indicado", ""), "cep": g.get("cep", ""), "numero": g.get("numero", ""), "complemento": g.get("complemento", "")}
        elif cadastro_minimo.ativo_para(ctx.conversa):   # 09/12/2026: só nome e CPF (10/12: + celular, passaporte); o resto vem dos genéricos da clínica
            if not (re.sub(r"\D", "", e.get("cpf") or "") or cadastro_minimo.passaporte(e) or re.sub(r"\D", "", e.get("cpf_responsavel") or "")):
                raise ValueError("CPF não informado: peça o CPF do paciente (estrangeiro: o número do passaporte; menor sem CPF: nome e CPF do responsável)")
            e = cadastro_minimo.completar(e)
        elif not re.sub(r"\D", "", e.get("cpf") or ""):
            raise ValueError("CPF não informado: peça o CPF; só cadastre sem CPF com dados_genericos=true, depois de o lead recusar os dados após UMA insistência")
        # 27/10/2026 (decisão da clínica): um cadastro por paciente. Só reaproveita o cadastro da conversa se for a MESMA pessoa
        # pelo nome; antes, "identidade confirmada" bastava e o cadastro do filho podia cair no do pai que estava falando.
        if ctx.conversa.get("id_paciente_tisaude") and _mesma_pessoa(ctx.conversa.get("paciente_tisaude_nome") or "", e["nome"]):
            return {"id": ctx.conversa["id_paciente_tisaude"], "aviso": "paciente já existia; use este id"}
        for p in (ctx.conversa.get("pacientes_adicionais") or []):   # segunda pessoa já cadastrada nesta conversa
            if p.get("nome") and _mesma_pessoa(p["nome"], e["nome"]):
                return {"id": p["id"], "aviso": f"{p['nome']} já tem cadastro nesta conversa; use este id"}
        sem_endereco = not re.sub(r"\D", "", e.get("cep") or "")   # 10/12/2026 (usuário): sem CEP do lead, o endereço fica em branco
        end = {"endereco": "", "bairro": "", "cidade": "", "uf": ""} if sem_endereco else ctx.viacep(e["cep"])
        if not end:
            raise ValueError("CEP inválido: peça ao lead para conferir o CEP")
        if _menor(e["nascimento"]) and not (e.get("responsavel") and e.get("cpf_responsavel")):
            raise ValueError("menor de idade: colete nome, parentesco e CPF do responsável antes de cadastrar")
        existente = ctx.ts.buscar_paciente(cpf=e["cpf"]) if re.sub(r"\D", "", e.get("cpf") or "") else None   # CPF já cadastrado: adota em vez de duplicar
        if isinstance(existente, dict) and existente.get("id"):
            _registrar_paciente(ctx, existente["id"], existente.get("nome"), confirmado=True)
            return {"id": existente["id"], "aviso": f"este CPF já está cadastrado como {existente.get('nome')}; use este id para agendar (não criei cadastro novo)"}
        cel_informado = str(e.get("celular") or "")
        if (_outra_pessoa(ctx.conversa, e["nome"]) and not e.get("dados_genericos") and not re.sub(r"\D", "", e.get("cpf_responsavel") or "")
                and not cadastro_minimo.celular(e, "") and "mesmo" not in cel_informado.lower()):
            # 12/12/2026 (clínica): cadastro = nome completo, celular e CPF/passaporte. O da amiga não pode sair com o celular do lead.
            raise ValueError("consulta de outra pessoa: o cadastro precisa do celular DELA com DDD. Peça ao lead (ex.: \"Me passa também o celular "
                             "dela com DDD, por gentileza?\") e chame criar_paciente de novo com o número em celular; se o lead disser que ela "
                             "não tem celular próprio ou usa este mesmo WhatsApp, passe celular='mesmo'")
        if cadastro_minimo.passaporte(e):   # 10/12/2026: o TI Saúde não tem campo de passaporte na API; vai na observação do agendamento para a recepção
            ctx.atualizar({"passaporte": cadastro_minimo.passaporte(e)})
        dados_tis = {"nome": e["nome"], "cpf": e.get("cpf", ""), "nascimento": e["nascimento"], "sexo": e.get("sexo") or "Feminino",
                     "celular": cadastro_minimo.celular(e, ctx.telefone), "email": e["email"], "indicado": e["como_conheceu"], "cep": e["cep"],
                     "n": e["numero"], "apt": e.get("complemento", ""), **end,
                     "responsavel": e.get("responsavel", ""), "parentesco_responsavel": e.get("parentesco_responsavel", ""),
                     "cpf_responsavel": e.get("cpf_responsavel", "")}
        try:
            p = ctx.ts.criar_paciente(dados_tis)
        except ts.TiSaudeErro as erro:
            reserva = (config.parametros().get("cadastro_generico") or {}).get("endereco_reserva") or {}
            end_reserva = ctx.viacep(reserva["cep"]) if sem_endereco and reserva.get("cep") else None
            if not end_reserva:
                raise
            # o TI Saúde recusou o cadastro sem endereço: vai com o da clínica (como antes de 10/12/2026) para o agendamento não travar
            logging.getLogger(__name__).warning("TI Saúde recusou paciente sem endereço (%s); usando o endereço de reserva", erro)
            p = ctx.ts.criar_paciente({**dados_tis, "cep": reserva["cep"], "n": reserva.get("numero", ""), **end_reserva})
            ctx.atualizar({"endereco_reserva_usado": True})
        _registrar_paciente(ctx, p["id"], e["nome"], confirmado=False, cadastro_generico=bool(e.get("dados_genericos")))
        if e.get("dados_genericos"):
            return {"id": p["id"], "aviso": "cadastro feito com dados genéricos e sem CPF; depois de agendar, avise o lead: " + str((config.parametros().get("cadastro_generico") or {}).get("aviso_ao_lead", ""))}
        return {"id": p["id"]}

    if nome == "buscar_horarios":
        inicio = date.fromisoformat(e["a_partir_de"]) if e.get("a_partir_de") else None
        dia_semana = (e.get("dia_semana") or "").strip().lower()
        hora = normalizar_hora(e.get("hora") or "")
        pedido = bool(dia_semana or hora)
        dias = max(1, min(int(e.get("dias") or 14), 60))
        if pedido:
            dias = max(dias, 60)   # 04/11/2026: dia da semana/hora pedidos olham 60 dias (pedido da clínica; 45 no 1º commit) (a Dra. só tinha sexta 17h três semanas à frente)
        prof_pedido = e["profissional"]
        ordem = list(PRIORIDADE) if prof_pedido == "prioridade" else [prof_pedido]   # 04/11/2026: lead sem médico escolhido → Dra. Luciana primeiro
        por_prof = [(p, ctx.ts.buscar_horarios(p, dias=dias, a_partir_de=inicio)) for p in ordem]
        periodo_vazio = None
        if not pedido and dias < 60 and not any(l for _, l in por_prof):
            # 10/12/2026 (caso Tayna): busca de 1 dia sem vaga voltava vazia e a Celeste sugeria outros dias "de cabeça", todos
            # cheios (15, 16, 14/12). Agora a própria busca segue até 60 dias e devolve os próximos livres de verdade.
            ini_vazio = inicio or date.today()
            periodo_vazio = (ini_vazio, ini_vazio + timedelta(days=dias - 1))
            dias = 60
            por_prof = [(p, ctx.ts.buscar_horarios(p, dias=dias, a_partir_de=inicio)) for p in ordem]
        from celeste.comum import config as _cfg
        n = int(((_cfg.parametros().get("ia") or {}).get("horarios") or {}).get("opcoes_por_vez", 3))
        cancelada_clinica = bool(ctx.conversa.get("cancelada_pela_clinica"))   # 17/11/2026 (clínica): consulta desmarcada pela clínica → 3 horários mais próximos
        if cancelada_clinica:
            n = max(n, 3)
        atendem_por_prof = [(p, filtrar_por_pedido(l, dia_semana, hora) if pedido else list(l)) for p, l in por_prof]
        pedido_sem_vaga = pedido and not any(l for _, l in atendem_por_prof)
        oferecer = selecionar_prioridade(por_prof if pedido_sem_vaga else atendem_por_prof, n)   # 22/10/2026: 2 horários do dia pedido (antes 3; em 14/10 a Celeste listava 12)
        total = sum(len(l) for _, l in por_prof)
        sem_vaga_no_dia = bool(inicio) and bool(oferecer) and oferecer[0]["data"] != inicio.isoformat()
        ja = list(ctx.conversa.get("horarios_oferecidos") or [])
        novos = [f"{l['data']} {l['hora']}" for l in oferecer if f"{l['data']} {l['hora']}" not in ja]
        ctx.conversa["horarios_oferecidos"] = (ja + novos)[-60:]
        prof_por_horario = dict(ctx.conversa.get("horarios_oferecidos_prof") or {})   # de quem é cada horário oferecido (agendar_consulta confere)
        prof_por_horario.update({f"{l['data']} {l['hora']}": l["profissional"] for l in oferecer})
        ctx.conversa["horarios_oferecidos_prof"] = dict(list(prof_por_horario.items())[-60:])
        ctx.atualizar({"horarios_oferecidos": ctx.conversa["horarios_oferecidos"], "horarios_oferecidos_prof": ctx.conversa["horarios_oferecidos_prof"]})
        descricao_pedido = " ".join(x for x in (dia_semana, ("às " + hora) if hora else "") if x).strip()
        profs = [p for p in ordem if any(l["profissional"] == p for l in oferecer)]
        aviso = "ofereça só estes, com o nome do profissional de cada um, e agende com esse profissional; se o lead quiser outro dia ou horário, chame de novo com a_partir_de, dia_semana ou hora"
        if cancelada_clinica:
            aviso += "; a consulta deste lead foi cancelada PELA CLÍNICA: peça desculpas pelo transtorno em uma frase (uma vez só) e ofereça os 3 horários acima, com dia da semana, data e hora"
        if prof_pedido == "prioridade" and profs == ["dr_lucas"]:
            aviso += "; a Dra. Luciana não tem vaga nesse(s) dia(s), estes são do Dr. Lucas: diga isso em uma frase e ofereça-os (não ofereça a Dra. Luciana em outro dia, a menos que o lead peça)"
        elif len(profs) > 1:
            aviso += "; são de profissionais diferentes: diga o nome em cada opção"
        if pedido_sem_vaga:
            aviso += f"; NÃO há {descricao_pedido} livre nos próximos {dias} dias: diga isso em uma frase, ofereça estes (os mais próximos) e nunca prometa avisar quando abrir"
        elif pedido:
            aviso += f"; estes são os PRÓXIMOS horários de {descricao_pedido} livres (podem estar semanas à frente): ofereça-os com a data"
        elif periodo_vazio and oferecer:
            a, b = (d.strftime("%d/%m") for d in periodo_vazio)
            trecho = a if a == b else f"de {a} a {b}"
            aviso += (f"; NÃO há vaga {trecho} e a busca já olhou os dias seguintes: estes são os PRÓXIMOS livres de verdade. "
                      "Diga isso em uma frase e ofereça estes; nunca sugira outro dia ou data que não veio desta busca")
        elif periodo_vazio:
            aviso += "; não há vaga nos próximos 60 dias com este(s) profissional(is): diga isso e chame sinalizar_revisao; nunca sugira datas"
        elif sem_vaga_no_dia:
            aviso += "; o dia pedido não tem vaga: avise em uma frase e ofereça estes, do dia mais próximo"
        return {"profissional": prof_pedido, "profissionais_oferecidos": profs, "livres": oferecer, "ha_mais_no_periodo": total > len(oferecer),
                "dia_pedido_sem_vaga": sem_vaga_no_dia, "pedido": {"dia_semana": dia_semana, "hora": hora}, "pedido_sem_vaga": pedido_sem_vaga,
                "horizonte_dias": dias, "sem_vaga_no_periodo_pedido": bool(periodo_vazio), "aviso": aviso}

    if nome == "agendar_consulta":
        chave = f"{e['data']} {e['hora']}"
        if chave not in (ctx.conversa.get("horarios_oferecidos") or []):
            raise ValueError("horário não veio de buscar_horarios; chame buscar_horarios e ofereça só o que está livre")
        prof_do_horario = (ctx.conversa.get("horarios_oferecidos_prof") or {}).get(chave)
        if prof_do_horario and prof_do_horario != e["profissional"]:   # 04/11/2026: horário do Dr. Lucas não pode virar consulta com a Dra. Luciana
            raise ValueError(f"esse horário é de {prof_do_horario}, não de {e['profissional']}; agende com profissional={prof_do_horario}")
        _sem_outra_consulta_ativa(ctx, int(e["id_paciente"]), e["data"], e["hora"])
        existente = _consulta_do_proprio_lead(ctx, e["profissional"], e["data"], e["hora"], int(e["id_paciente"]))
        if existente:
            a = existente
        else:
            obs = f"Agendado pela Celeste (IA) via WhatsApp | frente {ctx.conversa.get('frente')} | conversa {ctx.conversa.get('id')}"
            if ctx.conversa.get("passaporte"):
                obs += f" | estrangeiro, passaporte {ctx.conversa['passaporte']} (sem CPF no cadastro)"
            try:
                a = ctx.ts.agendar_consulta(id_paciente=int(e["id_paciente"]), profissional_id=e["profissional"],
                                            data=date.fromisoformat(e["data"]), hora=e["hora"], observacoes=obs)
            except Exception:
                existente = _consulta_do_proprio_lead(ctx, e["profissional"], e["data"], e["hora"], int(e["id_paciente"]))
                if not existente:
                    raise
                a = existente
        adicional = _paciente_adicional(ctx.conversa, int(e["id_paciente"]))
        if adicional:   # 12/12/2026 (clínica): 2ª pessoa na mesma conversa = mais uma consulta da Celeste, sem trocar a de quem fala
            outras = [x for x in (ctx.conversa.get("agendamentos_adicionais") or []) if str(x.get("id")) != str(a["id"])]
            ctx.conversa["agendamentos_adicionais"] = outras + [{
                "id": int(a["id"]), "id_paciente": int(e["id_paciente"]), "nome": adicional.get("nome") or "", "data": e["data"], "hora": e["hora"],
                "profissional": e["profissional"], "agendado_em": datetime.now(timezone.utc).isoformat()}]
            ctx.atualizar({"agendamentos_adicionais": ctx.conversa["agendamentos_adicionais"]})
        else:
            ctx.atualizar({"id_agendamento_tisaude": a["id"], "status": "Agendado", "agendado_em": datetime.now(timezone.utc),
                           "agendamento": {"data": e["data"], "hora": e["hora"], "profissional": e["profissional"]},
                           "cancelada_pela_clinica": None})
        saida = {"id_agendamento": a["id"], "data": e["data"], "hora": e["hora"], "status": ts.STATUS.get(a.get("status"))}
        if adicional:
            saida["aviso"] = (f"consulta de {adicional.get('nome') or 'outra pessoa'} marcada (id_agendamento {a['id']}); a consulta de quem fala "
                              "continua como estava. Confirme ao lead dizendo o nome dela")
        if existente:
            saida["aviso"] = ("esta consulta já estava marcada no sistema para este paciente (uma resposta anterior foi interrompida por "
                              "mensagem nova): confirme ao lead que está agendada; nunca diga que o horário foi ocupado por outra pessoa")
        return saida

    if nome == "consultar_agendamento":
        ida = ctx.conversa.get("id_agendamento_tisaude")
        if not ida:
            return {"agendada": False, "aviso": "não há consulta agendada nesta conversa"}
        d = ctx.ts.detalhe_agendamento(int(ida))
        cal = {36: "dr_lucas", 1: "dra_luciana"}
        prof_nome = {"dr_lucas": "Dr. Lucas Vieira", "dra_luciana": "Dra. Luciana Passoni"}
        ag = dict(ctx.conversa.get("agendamento") or {})
        prof = cal.get(d.get("idCalendario"), ag.get("profissional"))
        status = "Desmarcado" if (d.get("deletado") or d.get("status") == -2) else ts.STATUS.get(d.get("status"), str(d.get("status")))
        ag.update({"data": str(d.get("data") or ag.get("data") or "")[:10], "hora": str(d.get("hora") or ag.get("hora") or "")[:5], "profissional": prof, "status": status})
        ctx.atualizar({"agendamento": ag})
        return {"agendada": status not in ("Desmarcado",), "id_agendamento": int(ida), "data": ag["data"], "hora": ag["hora"],
                "profissional": prof_nome.get(prof, prof), "status": status, "aviso": "responda ao lead com exatamente estes dados"}

    if nome == "reagendar":
        chave = f"{e['data']} {e['hora']}"
        if chave not in (ctx.conversa.get("horarios_oferecidos") or []):
            raise ValueError("horário não veio de buscar_horarios")
        a = ctx.ts.reagendar(int(e["id_agendamento"]), date.fromisoformat(e["data"]), e["hora"])
        extras = list(ctx.conversa.get("agendamentos_adicionais") or [])
        if any(str(x.get("id")) == str(e["id_agendamento"]) for x in extras):   # 12/12/2026: é a consulta da outra pessoa; a de quem fala não muda
            extras = [{**x, "data": e["data"], "hora": e["hora"]} if str(x.get("id")) == str(e["id_agendamento"]) else x for x in extras]
            ctx.conversa["agendamentos_adicionais"] = extras
            ctx.atualizar({"agendamentos_adicionais": extras})
            return {"ok": True, "data": a.get("data"), "hora": a.get("hora")}
        ag = dict(ctx.conversa.get("agendamento") or {})   # 26/10/2026: mantém o profissional; nova data zera os lembretes (C48/C24/CHOJ) e a confirmação
        ag.update({"data": e["data"], "hora": e["hora"], "status": "Marcado"})
        ctx.atualizar({"agendamento": ag, "status": "Agendado", "rotinas_consulta": {}, "reagendado_em": datetime.now(timezone.utc),
                       "cancelada_pela_clinica": None})   # 17/11/2026: remarcou, volta ao fluxo normal (2 horários)
        return {"ok": True, "data": a.get("data"), "hora": a.get("hora")}

    if nome == "cancelar":
        motivo = (e.get("motivo_do_lead") or "").strip() or "não informado"   # 26/10/2026: motivo é opcional; a alternativa e a confirmação não
        solucao = (e.get("solucao_oferecida") or "").strip()
        if len(solucao) < 4:
            raise ValueError("ainda não houve tentativa de solução: ofereça uma saída para o motivo (remarcar com horários de buscar_horarios, valor, dúvida) com escassez, e só cancele se o lead insistir")
        if not e.get("lead_confirmou_apos_solucao"):
            raise ValueError("o lead ainda não confirmou o cancelamento depois da solução oferecida; aguarde a resposta dele")
        ctx.ts.cancelar(int(e["id_agendamento"]), f"{motivo} | oferecido: {solucao}")
        extras = list(ctx.conversa.get("agendamentos_adicionais") or [])
        if any(str(x.get("id")) == str(e["id_agendamento"]) for x in extras):   # 12/12/2026: cancelou só a consulta da outra pessoa
            extras = [x for x in extras if str(x.get("id")) != str(e["id_agendamento"])]
            ctx.conversa["agendamentos_adicionais"] = extras
            ctx.atualizar({"agendamentos_adicionais": extras})
            return {"ok": True, "aviso": "cancelada só a consulta da outra pessoa; a de quem fala continua marcada"}
        campos = {"status": "Irá nos retornar", "id_agendamento_tisaude": None, "motivo_cancelamento": motivo, "solucao_oferecida": solucao,
                  "horarios_oferecidos": [], "consulta_desmarcada_em": datetime.now(timezone.utc)}
        if ctx.conversa.get("canal") == "mktzap":
            # 21/12/2026 (clínica): consulta que a Celeste marcou e o paciente desmarcou é da equipe de consultas canceladas. Depois da
            # despedida o atendimento vai para a caixinha dela no MarketZap (mktzap.setor_por_motivo.consulta_desmarcada) e a Celeste
            # sai da conversa; o lead não recebe mais template nem lembrete dela.
            campos.update({"status": "Encaminhado à recepção", "motivo_encaminhamento": "consulta_desmarcada", "aberta": False})
            ctx.atualizar(campos)
            ctx.encerrar = True
            return {"ok": True, "aviso": "consulta desmarcada. Depois da sua despedida o atendimento passa para a equipe da clínica que cuida de "
                                         "consultas desmarcadas: confirme o cancelamento em um balão, despeça-se com carinho e NÃO ofereça horários, "
                                         "não faça pergunta e não diga que você vai retornar"}
        ctx.atualizar(campos)
        return {"ok": True}

    if nome == "encaminhar_recepcao":
        if e["motivo"] == "paciente_em_tratamento" and not ctx.conversa.get("id_paciente_tisaude"):
            # 04/12/2026 (clínica): a Celeste confirma no TI Saúde se a pessoa é mesmo paciente antes de passar para a recepção
            if ctx.conversa.get("cpf_sem_cadastro"):
                raise ValueError("o CPF informado não tem cadastro na clínica: o lead não é paciente. Não encaminhe; diga com naturalidade que não "
                                 "localizou o cadastro e que você mesma cuida do agendamento da consulta, e siga para a agenda (pré-cadastro)")
            if not e.get("cpf_pedido_e_nao_informado"):
                raise ValueError("cadastro ainda não confirmado: a palavra do lead não basta. Peça o CPF em um balão ('Me passa o seu CPF, por favor, "
                                 "para eu localizar o seu cadastro aqui?') e chame buscar_paciente. Encontrou → avise que a recepção cuida e encaminhe. "
                                 "Não encontrou → não é paciente: siga com o agendamento")
            e = {**e, "resumo": "ATENÇÃO: cadastro NÃO confirmado no TI Saúde (lead não informou o CPF). " + e["resumo"]}
        ctx.avisar_recepcao(e["motivo"], e["resumo"])
        ctx.atualizar({"status": "Encaminhado à recepção", "motivo_encaminhamento": e["motivo"], "aberta": False})
        ctx.encerrar = True
        return {"ok": True, "aviso": "botão 'Falar com Recepção' será enviado automaticamente após suas mensagens; não escreva link nem número"}

    if nome == "registrar_opt_out":
        ctx.atualizar({"status": "Não quer (opt-out)", "aberta": False, "opt_out": True, "opt_out_em": datetime.now(timezone.utc), "horarios_oferecidos": []})
        ctx.encerrar = True
        return {"ok": True}

    if nome == "enviar_video":
        enviados = ctx.conversa.get("videos_enviados") or []
        if e["video"] in enviados and not e.get("reenviar"):
            return {"ok": False, "aviso": "vídeo já enviado nesta conversa; confirme com o lead se ele quer de novo e, se sim, chame com reenviar=true"}
        wamid = ctx.enviar_video(e["video"])
        ctx.atualizar({"videos_enviados": enviados + [e["video"]]})
        return {"ok": True, "wamid": wamid}

    if nome in ("enviar_antes_e_depois", "enviar_antes_e_depois_tratamento"):
        # 15/10/2026 (clínica): UMA foto por pedido; se o lead pedir mais, a chamada seguinte manda a próxima ainda não enviada
        from celeste.comum import config as _cfg
        p = _cfg.parametros()
        if nome == "enviar_antes_e_depois":
            grupo, bloco, slug, geral = "doenca", p["antes_e_depois"]["doencas"], e["doenca"], None
        else:
            grupo, bloco, slug, geral = "tratamento", p["antes_e_depois_tratamentos"]["tratamentos"], e["tratamento"], p["antes_e_depois_tratamentos"].get("geral") or []
        enviadas = list(ctx.conversa.get("fotos_enviadas") or [])
        prox = proxima_foto(bloco, slug, enviadas, geral)
        if not prox:
            return {"ok": False, "aviso": "não há mais fotos disponíveis para isso nesta conversa; indique a seção de resultados do site"}
        s, arquivo = prox
        wamid = ctx.enviar_imagem(f"{grupo}:{s}:{arquivo}")
        ctx.atualizar({"fotos_enviadas": enviadas + [arquivo]})
        return {"ok": True, "wamid": wamid, "aviso": "UMA foto sai logo depois do seu primeiro balão, com legenda; o resto da sua resposta vem depois dela. Se o lead pedir mais, chame de novo."}

    if nome == "enviar_imagem_referencia":   # 06/11/2026: imagem composta inteira (sem recorte); a Celeste aponta a posição e pergunta se se parece
        from celeste.comum import config as _cfg
        cfg = _cfg.parametros()["imagens_referencia"]
        item = cfg["doencas"][e["doenca"]]
        chave = item["imagem"]
        if chave == "comuns":
            chave = "doencas_comuns_masculina" if e.get("sexo") == "masculino" else "doencas_comuns_feminina"
        arquivo = cfg["imagens"][chave]["arquivo"]
        enviadas = list(ctx.conversa.get("imagens_referencia_enviadas") or [])
        if arquivo in enviadas:
            return {"ok": False, "aviso": f"essa imagem já foi enviada nesta conversa; a {item['nome']} é {item['posicao']}. Só aponte a posição, sem reenviar."}
        wamid = ctx.enviar_imagem(f"referencia:{chave}:{arquivo}")
        ctx.atualizar({"imagens_referencia_enviadas": enviadas + [arquivo]})
        return {"ok": True, "wamid": wamid, "imagem": cfg["imagens"][chave]["descricao"], "posicao_da_doenca": item["posicao"],
                "aviso": f"A imagem (com várias condições) sai logo depois do seu primeiro balão. No balão seguinte diga que a {item['nome']} é {item['posicao']} e pergunte se se parece com o que ele está vivendo. Não confirme nem negue diagnóstico depois."}

    if nome == "sinalizar_revisao":
        pend = juntar_duvida(ctx.conversa.get("duvidas_pendentes") or [], e["duvida"][:300])
        # 21/12/2026 (clínica, caso da barba): a resposta depende da CLÍNICA, não do lead. `pendente_clinica` tira a conversa dos
        # lembretes ("Aguardo seu retorno", "Fulano?") até a equipe marcar a pendência como resolvida no painel.
        ctx.atualizar({"revisar": True, "revisar_motivo": "dúvida fora da base de conhecimento", "duvidas_pendentes": pend,
                       "pendente_clinica": True, "pendente_clinica_em": datetime.now(timezone.utc)})
        return {"ok": True, "aviso": "equipe avisada; diga ao lead que vai confirmar e retornar"}

    if nome == "registrar_nome":   # 28/10/2026: cadastro com nome de empresa; a mensagem fixa do "Agora não" saiu "Entendo, Ecolife!"
        ctx.atualizar({"nome_tratamento": " ".join(e["nome"].split())[:40]})
        return {"ok": True}

    if nome == "registrar_indicacao":   # 08/12/2026 (clínica): a mãe vai passar o contato para a filha agendar sozinha
        if ctx.gravar_indicacao is None:
            raise ValueError("registro de indicação indisponível nesta conversa")
        d = ctx.gravar_indicacao({"whatsapp": e["whatsapp"], "nome": e["nome"], "relacao": e["relacao"], "resumo": e["resumo"]})
        feitas = list(ctx.conversa.get("indicacoes_registradas") or []) + [{"telefone": d["telefone"], "nome": d["nome"], "relacao": d["relacao"]}]
        ctx.atualizar({"indicacoes_registradas": feitas})
        return {"ok": True, "aviso": f"Anotado. Agradeça em um balão curto e diga que, quando {d['nome'] or 'ela'} chamar neste mesmo WhatsApp da clínica, "
                                     "você já vai estar com o caso. Não escreva para o número indicado: a pessoa é que chama."}

    if nome == "atualizar_status":
        status = e["status"]
        if status == "Vamos retornar na data solicitada" and not e.get("data_retorno"):
            status = "Irá nos retornar"   # sem data concreta, cai na cadência padrão
        campos: dict = {"status": status}
        if status == "Não é lead":   # 07/11/2026 (clínica): fornecedor/empresa/engano: conversa encerrada, fora dos lembretes e da esteira (recontato null)
            campos.update({"aberta": False, "nao_lead": True, "nao_lead_em": datetime.now(timezone.utc)})
        if status == "Consulta já agendada":   # 10/12/2026 (clínica, caso Gabriel): a esposa já tinha agendado e ele ainda recebeu 2 lembretes
            campos.update({"aberta": False, "ja_agendada_em": datetime.now(timezone.utc)})
            ctx.encerrar = True   # depois do balão de agradecimento, o atendimento é finalizado no MarketZap
        if e.get("data_retorno"):
            campos["proximo_recontato_em"] = e["data_retorno"]
        campos["horarios_oferecidos"] = []   # assunto fechado sem agendamento: lista antiga não gera lembrete errado (incidente 13/10)
        ctx.atualizar(campos)
        return {"ok": True}

    raise ValueError(f"ferramenta desconhecida: {nome}")


def _menor(nascimento_br: str) -> bool:
    try:
        d = datetime.strptime(nascimento_br, "%d/%m/%Y").date()
    except ValueError:
        return False
    hoje = date.today()
    return (hoje.year - d.year - ((hoje.month, hoje.day) < (d.month, d.day))) < 18
