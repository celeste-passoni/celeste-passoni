# -*- coding: utf-8 -*-
"""Montagem do prompt da Celeste em camadas estáveis (para o prompt caching funcionar).

Camadas, nesta ordem:
  1. parâmetros da clínica (YAML renderizado)        ← estável
  2. base de conhecimento + guia de linguagem         ← estável
  3. prompt da frente                                 ← estável (por frente)
  --- cache_control aqui ---
  4. contexto do lead (varia por conversa)            ← volátil, vai na 1ª mensagem do usuário
"""
from __future__ import annotations

import re
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo
from typing import Any

import yaml

from celeste.comum import cadastro_minimo

from celeste.comum import config
from celeste.comum import nomes as nomes_pessoa

ARQUIVOS_CONHECIMENTO = ["01-base-conhecimento-clinica.md", "02-guia-de-linguagem.md", "03-exemplos-de-conversas.md",
                         "04-referencias-imprensa-e-resultados.md"]
PROMPTS_FRENTE = {"leads_perdidos": "leads-perdidos-v0.md"}


def _lookup(dados: dict, caminho: str) -> Any:
    cur: Any = dados
    for parte in caminho.split("."):
        if isinstance(cur, dict) and parte in cur:
            cur = cur[parte]
        elif isinstance(cur, list):   # lista de itens com `id` (ex.: consultas.dra_luciana.valor_texto)
            achado = next((x for x in cur if isinstance(x, dict) and str(x.get("id")) == parte), None)
            if achado is None:
                return None
            cur = achado
        else:
            return None
    return cur


def renderizar(texto: str, dados: dict) -> str:
    """Substitui {{a.b.c}} pelos valores do YAML; listas/dicts viram YAML inline; desconhecidos ficam."""
    def sub(m):
        v = _lookup(dados, m.group(1).strip())
        if v is None:
            return m.group(0)
        if isinstance(v, (dict, list)):
            return yaml.safe_dump(v, allow_unicode=True, sort_keys=False).strip()
        return str(v)
    return re.sub(r"\{\{([^{}]+)\}\}", sub, texto)


_SKIP = re.compile(r"<!--\s*prompt:skip\s*-->.*?<!--\s*/prompt:skip\s*-->\s*", re.S)


def para_modelo(texto: str) -> str:
    """Remove dos documentos os blocos marcados para não ir ao modelo (histórico, operacional, repetições)."""
    texto = _SKIP.sub("", texto)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()


@lru_cache(maxsize=8)
def camadas_estaveis(frente: str) -> str:
    p = config.parametros()
    partes = ["# PARÂMETROS DA CLÍNICA (fonte da verdade)\n\n```yaml\n" + yaml.safe_dump(
        {k: p[k] for k in ("clinica", "consultas", "consulta_inclui", "levar_no_dia", "politicas", "pre_cadastro_campos",
                           "pre_cadastro_observacao", "pre_cadastro_menor_de_idade", "encaminhado_por", "procedimentos_permitidos")
         if k in p}, allow_unicode=True, sort_keys=False) + "```"]
    partes[0] = renderizar(partes[0], p)
    for nome in ARQUIVOS_CONHECIMENTO:
        partes.append(para_modelo(renderizar((config.RAIZ / "knowledge" / nome).read_text(encoding="utf-8"), p)))
    prompt_frente = (config.RAIZ / "prompts" / PROMPTS_FRENTE[frente]).read_text(encoding="utf-8")
    prompt_frente = prompt_frente.split("---", 1)[1] if "\n---\n" in prompt_frente else prompt_frente  # tira o cabeçalho de notas
    partes.append("# INSTRUÇÃO DA FRENTE\n\n" + para_modelo(renderizar(prompt_frente, p)))
    return "\n\n---\n\n".join(partes)


def contexto_lead(conversa: dict) -> str:
    """Bloco volátil com o que se sabe do lead (vai na primeira mensagem do usuário)."""
    linhas = ["[CONTEXTO DO LEAD — não repita isto para o lead]"]
    if conversa.get("nome_tratamento"):
        linhas.append(f"- Como chamar o lead: {conversa['nome_tratamento']} (ele disse; o nome do cadastro é outro).")
    if conversa.get("id_paciente_tisaude"):
        nome_ts = (conversa.get("paciente_tisaude_nome") or "").strip()
        nome_lead = (conversa.get("nome") or "").strip()
        bate = bool(nome_ts and nome_lead) and nome_lead.split()[0].lower() in nome_ts.lower()
        if bate or not nome_ts or conversa.get("identidade_confirmada"):
            linhas.append(f"- TI Saúde: JÁ É PACIENTE cadastrado (id {conversa['id_paciente_tisaude']}" + (f", nome {nome_ts}" if nome_ts else "") + "). "
                          "Para a consulta DELE(A), não chame buscar_paciente nem criar_paciente; use este id. Se a consulta for para OUTRA pessoa "
                          "(filho, cônjuge), ela precisa do cadastro próprio: buscar_paciente com o CPF dela ou, se não existir, os dados dela e criar_paciente.")
        else:
            linhas.append(f"- TI Saúde: este NÚMERO está no cadastro de outra pessoa: {nome_ts} (id {conversa['id_paciente_tisaude']}). "
                          f"ANTES de agendar, confirme com naturalidade se a consulta é para {nome_ts.split()[0].title()} ou para quem está falando "
                          f"(ex.: 'Vi aqui que esse número está no cadastro de {nome_ts.split()[0].title()}. A consulta é para ele(a) ou para você?'). "
                          f"Se for para {nome_ts.split()[0].title()}, agende com o id {conversa['id_paciente_tisaude']}. Se for para outra pessoa: pergunte se ela já tem cadastro na clínica "
                          f"e peça o CPF; chame buscar_paciente com o CPF (é o CPF que identifica a pessoa, não o telefone). Só se o CPF não existir, faça o pré-cadastro completo e use criar_paciente.")
    elif conversa.get("pacientes_mesmo_numero"):
        nomes = ", ".join((p.get("nome") or "?").title() for p in conversa["pacientes_mesmo_numero"])
        linhas.append(f"- TI Saúde: este NÚMERO está no cadastro de {len(conversa['pacientes_mesmo_numero'])} pessoas ({nomes}). Quem está falando pode ser uma delas ou outra pessoa. "
                      "Antes de agendar, pergunte com naturalidade se já é paciente da clínica e peça o CPF; chame buscar_paciente com o CPF (é o CPF que identifica a pessoa, não o telefone). "
                      "Nunca diga que o CPF 'está vinculado a outra pessoa' sem o resultado de buscar_paciente. Só se o CPF não existir, faça o pré-cadastro e use criar_paciente.")
    elif conversa.get("paciente_tisaude_ausente"):
        linhas.append("- TI Saúde: número NÃO cadastrado (já verificado pelo sistema). Não chame buscar_paciente; faça o pré-cadastro antes de agendar. "
                      "Exceção: se o lead disser que já é paciente ou que já faz tratamento na clínica, peça o CPF e chame buscar_paciente com ele "
                      "(o cadastro pode estar em outro telefone); só encaminhe à recepção se o cadastro for encontrado.")
    extras = conversa.get("pacientes_adicionais") or []
    if extras:
        linhas.append("- OUTROS PACIENTES já cadastrados nesta conversa (cada um com o próprio cadastro; para agendar para eles, use o id deles): "
                      + "; ".join(f"{p.get('nome') or '?'} (id {p['id']})" for p in extras))
    for x in conversa.get("agendamentos_adicionais") or []:   # 12/12/2026: consultas das outras pessoas desta conversa
        prof_x = {"dra_luciana": "Dra. Luciana Passoni", "dr_lucas": "Dr. Lucas Vieira"}.get(x.get("profissional"), x.get("profissional") or "")
        linhas.append(f"- CONSULTA DE OUTRA PESSOA marcada nesta conversa (TI Saúde id {x.get('id')}): {x.get('nome') or '?'}, "
                      f"{_br(x.get('data'))} às {str(x.get('hora') or '')[:5]} com {prof_x}. Para trocar ou desmarcar a dela, use este id.")
    ag = conversa.get("agendamento") or {}
    if conversa.get("id_agendamento_tisaude"):
        ida = conversa["id_agendamento_tisaude"]
        prof = {"dra_luciana": "Dra. Luciana Passoni", "dr_lucas": "Dr. Lucas Vieira"}.get(ag.get("profissional"), ag.get("profissional") or "")
        quando = f"{_br(ag.get('data'))} às {str(ag.get('hora') or '')[:5]}" if ag.get("data") else "data não registrada"
        if 900000 <= int(ida) <= 999999:   # ids simulados (TiSaudeSimulado); os reais têm 8 dígitos
            linhas.append(f"- CONSULTA (SIMULAÇÃO DE TESTE, id {ida}): {quando} com {prof}. Este agendamento NÃO existe no TI Saúde real; foi só simulado.")
        else:
            linhas.append(f"- CONSULTA AGENDADA (TI Saúde id {ida}), último registro conhecido: {quando} com {prof}. "
                          "Se o lead falar da consulta (quando é, confirmar, trocar, desmarcar), chame consultar_agendamento ANTES de responder e use o que o sistema devolver. "
                          "NUNCA deduza que um agendamento falhou ou mudou a partir de buscar_horarios: o horário do lead nunca aparece como livre justamente porque está reservado para ele.")
    if conversa.get("indicado_por"):   # 08/12/2026: contato indicado por um lead (jobs: comum/indicacoes.py)
        por = conversa["indicado_por"] or {}
        quem = (por.get("nome") or "o lead").strip()
        rel = (conversa.get("indicacao_relacao") or "").strip()
        linhas.append(f"- INDICAÇÃO: esta pessoa{f' ({rel} de {quem})' if rel else ''} chegou porque {quem} conversou com você e disse que ia passar "
                      "o seu contato para ela agendar. É ela quem escreveu agora. Resumo do que foi conversado: "
                      f"{conversa.get('indicacao_resumo') or '(sem resumo)'} "
                      f"Na apresentação, diga que {quem} já tinha falado do caso dela com você, para ela não precisar contar tudo de novo; "
                      "confirme os pontos principais com ela, com naturalidade, e siga o atendimento normal (diagnóstico, valores se ela "
                      "perguntar, agenda). O cadastro e a consulta são DELA, com os dados dela.")
    if cadastro_minimo.ativo_para(conversa):   # 09/12/2026 (clínica): pré-cadastro simplificado; 10/12/2026: para todos, com celular e passaporte
        linhas.append("- CADASTRO SIMPLIFICADO (decisão da clínica, 10/12/2026; vale acima da regra do Pré-cadastro, da lista de campos e dos exemplos): "
                      "quando o lead escolher o horário, peça SÓ estes dados do PACIENTE, num balão: nome completo sem abreviação e CPF. " + ("NUNCA peça o "
                      "celular: é o deste WhatsApp, o sistema já tem. Ex.: \"Perfeito! Para eu reservar o horário, me informa o seu nome completo e o seu "
                      "CPF, por gentileza?\"" if cadastro_minimo.tem_celular(conversa) else
                      "O número desta conversa não veio do sistema: peça também o celular com DDD e passe em celular. Ex.: \"Perfeito! Para eu reservar "
                      "o horário, me informa o seu nome completo, o seu celular com DDD e o seu CPF, por gentileza?\"") + " NÃO fale em passaporte nem em "
                      "estrangeiro no pedido; SÓ se o lead disser que é estrangeiro ou que não tem CPF por ser de outro país, peça o número do passaporte "
                      "(no lugar do CPF) e passe em passaporte. Se a consulta for de OUTRA pessoa "
                      "(amiga, marido, filha; decisão da clínica, 12/12/2026), o cadastro é com os dados DELA e aí o celular ENTRA no pedido, porque "
                      "o deste WhatsApp é de quem está falando: peça, num balão, o nome completo, o celular com DDD e o CPF dela (ex.: \"Para eu "
                      "reservar o horário da Márcia, me passa o nome completo, o celular com DDD e o CPF dela, por gentileza?\"; se o nome completo "
                      "já veio, peça só o celular e o CPF) e passe o número em celular. Se faltar o celular, peça antes de cadastrar; se o lead "
                      "disser que ela não tem celular próprio ou usa este mesmo WhatsApp, passe celular='mesmo'. Paciente menor de idade sem CPF: peça o nome completo e o CPF do responsável e cadastre o menor "
                      "com responsavel, parentesco_responsavel e cpf_responsavel, CPF dele vazio. Nunca peça data de nascimento, sexo, e-mail, CEP, endereço "
                      "nem como nos conheceu. Nome abreviado ou incompleto: peça por extenso. Ao chamar criar_paciente passe nome, cpf (ou vazio), celular vazio "
                      "(paciente que está falando; outra pessoa: o celular dela), passaporte (ou vazio), o sexo deduzido pelo nome, dados_genericos false e os outros campos vazios (o sistema completa). "
                      "Depois de agendar, diga em uma frase que no dia da consulta a recepção completa o cadastro.")
    if conversa.get("canal") == "mktzap":   # 09/12/2026 (caso final 1482): no número oficial não existe botão da recepção
        linhas.append("- CANAL: número oficial da clínica (MarketZap). Ao encaminhar à recepção NÃO existe botão 'Falar com Recepção' e o lead "
                      "não precisa tocar em nada: a recepção assume ESTA conversa. Diga, por exemplo, \"Já passei para a nossa recepção, "
                      "eles continuam com você por aqui mesmo 💛\". Nunca fale em botão nem em outro número. "
                      "Motivo pediu_comercial: \"Já passei para o nosso time comercial, eles continuam com você por aqui mesmo 💛\". "
                      "Motivo receitas_medicas: \"Já passei para o nosso setor de receitas médicas, eles continuam com você por aqui mesmo 💛\". "
                      "Motivo compra_produtos: \"Já passei o seu pedido para a nossa equipe, eles continuam com você por aqui mesmo 💛\".")
    if conversa.get("lead_novo") and not conversa.get("ultimo_template_em") and not conversa.get("template_origem"):
        # 14/12/2026 (clínica): lead que acabou de chegar ao número oficial e veio direto para a Celeste (comum/lead_novo.py)
        em = conversa.get("lead_novo_em")
        quando = f" ({em.astimezone(ZoneInfo(config.FUSO)).strftime('%d/%m às %Hh%M')})" if isinstance(em, datetime) else ""
        linhas.append(f"- LEAD NOVO: primeiro contato com a clínica, chegou agora pelo número oficial{quando}. Não recebeu template seu e "
                      "nunca falou com ninguém da equipe. Antes da sua primeira mensagem o sistema da clínica já enviou a ele uma saudação "
                      "automática de boas-vindas. Vale a regra \"Lead novo\" da instrução da frente.")
    if conversa.get("origem") == "espontaneo":
        linhas.append("- Origem: espontâneo (o lead escreveu primeiro; nenhum template foi enviado a ele)")
    linhas.extend(_linhas_recepcao(conversa))
    for rotulo, chave in (("Nome", "nome"), ("Telefone", "contato"), ("Frente", "frente"), ("Origem", "origem") if conversa.get("origem") != "espontaneo" else ("", ""),
                          ("Último contato anterior", "ultimo_contato_anterior"), ("Resumo da conversa anterior", "resumo_contexto"),
                          ("Objeção anterior", "objecao_anterior"), ("Modalidade de interesse", "modalidade_interesse"),
                          ("Template que originou", "template_origem"), ("Status atual", "status"), ("Paciente TI Saúde id", "id_paciente_tisaude")):
        v = conversa.get(chave) if chave else None
        if v and chave == "nome" and not conversa.get("nome_tratamento") and not nomes_pessoa.primeiro_nome_real(v):
            # 13/11/2026 (caso "Deus É Fiel"): o nome vem do perfil do WhatsApp e nem sempre é de pessoa
            linhas.append(f"- Nome no perfil/cadastro: {v} (o sistema NÃO reconheceu como nome de pessoa. Se for frase, expressão religiosa, "
                          "apelido de perfil, cargo, empresa ou emoji, NUNCA chame o lead por ele: fale sem nome e, na apresentação, pergunte "
                          '"Por gentileza, com quem eu falo?"; quando ele responder, chame registrar_nome. Se parece nome de pessoa com grafia '
                          'incomum (letras repetidas, sem acento, estrangeiro), também NÃO use nem corrija a grafia: pergunte "Como você prefere ser '
                          'chamado?" e use exatamente o que ele disser.)')
        elif v:
            linhas.append(f"- {rotulo}: {v}")
    return "\n".join(linhas)


def _linhas_recepcao(conversa: dict) -> list[str]:
    """07/12/2026 (clínica): o lead veio da recepção para a Celeste no número oficial. O que ela precisa saber da conversa
    anterior e como entrar nela (jobs/passagem.py grava estes campos)."""
    linhas = []
    resumo, pendencia = conversa.get("resumo_recepcao"), conversa.get("pendencia_recepcao")
    if conversa.get("assumida_da_recepcao"):
        linhas.append(
            "- ATENDIMENTO ASSUMIDO DA RECEPÇÃO: esta conversa já estava em andamento com a equipe da clínica, neste mesmo WhatsApp, e "
            "agora é sua. As mensagens da equipe aparecem no histórico marcadas como enviadas por uma pessoa da equipe. Para o lead é a "
            "MESMA conversa: continue do ponto em que parou, no mesmo assunto e no mesmo tom. NÃO se apresente, NÃO cumprimente de novo, "
            "NÃO diga que está assumindo o atendimento nem que é outra pessoa, e não repita o que já foi informado nem pergunte de novo "
            "o que o lead já respondeu. Só diga o seu nome em dois casos: se o lead perguntar com quem está falando, ou se ele te chamar "
            "por outro nome (o de uma atendente). Aí corrija com naturalidade, em uma frase, dizendo que quem está atendendo agora é a "
            "Celeste, e siga a conversa.")
        if conversa.get("atendente_anterior"):
            linhas.append(f"- Atendente que falava com o lead antes de você: {conversa['atendente_anterior']} (não use esse nome; não é você).")
    elif resumo or conversa.get("conversa_recepcao_importada"):
        linhas.append("- Este lead JÁ CONVERSOU com a recepção da clínica neste mesmo WhatsApp antes do seu contato (as mensagens da equipe "
                      "estão no histórico, marcadas). Use o que já foi dito: não repita informação que ele já recebeu nem pergunte de novo o que ele já respondeu.")
    if resumo:
        linhas.append(f"- Resumo da conversa com a recepção: {resumo}")
    if pendencia:
        linhas.append(f"- O que ficou em aberto por último: {pendencia}")
    return linhas


DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]


def _br(iso: str | None) -> str:
    """'2026-10-12' → 'segunda-feira, 12/10/2026'."""
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(str(iso)[:10])
        return f"{DIAS[d.weekday()]}, {d.strftime('%d/%m/%Y')}"
    except ValueError:
        return str(iso)


def formato_saida(agora: datetime | None = None) -> str:
    """Bloco volátil do system (depois do cache): data/hora atual e regras operacionais."""
    p = config.parametros()["ia"]
    agora = agora or datetime.now(ZoneInfo(config.FUSO))
    return (f"AGORA: {DIAS[agora.weekday()]}, {agora.strftime('%d/%m/%Y %H:%M')} (horário de São Paulo). "
            "Use esta data para interpretar 'hoje', 'amanhã', 'semana que vem', 'mês que vem' e para preencher datas nas ferramentas.\n"
            f"FORMATO: responda só com as mensagens para o lead, separando cada balão por uma linha contendo apenas ---. "
            f"Entre {p['baloes_por_resposta']['min']} e {p['baloes_por_resposta']['max']} balões, no máximo {p['emojis_max_por_mensagem']} emojis por balão. "
            "Nunca escreva nada além das mensagens (sem títulos, sem explicações). "
            "Única exceção: quando a regra da despedida ou a da reação com emoji mandar não responder, escreva apenas [sem resposta] e nada mais (o sistema não envia nada ao lead). "
            "PONTUAÇÃO: nunca use travessão ou hífen como pontuação no meio da frase (nada de ' — ' ou ' - '), e não use dois-pontos para emendar frases ('conferi no sistema: não tem'); use vírgula ou ponto, como numa conversa de WhatsApp. "
            "FORMATAÇÃO: horários, datas e dias da semana sempre em texto normal, sem negrito (*...*), itálico (_..._) ou sublinhado; escreva 'terça, 14/10, às 14h'.\n"
            "REGRAS OPERACIONAIS: se disser que vai enviar um vídeo, chame enviar_video na MESMA resposta. "
            "Se o lead pedir para ser chamado em uma data ou período ('mês que vem', 'depois do dia 15'), converta para uma data concreta "
            "(AAAA-MM-DD, ou AAAA-MM-DDTHH:MM se ele disse a hora) em atualizar_status; se não houver data, use o status 'Irá nos retornar'. "
            "Só ofereça horários que vieram de buscar_horarios nesta conversa. "
            "Ao encaminhar à recepção, NÃO escreva o link nem o número: um botão 'Falar com Recepção' é enviado automaticamente "
            "logo depois das suas mensagens; apenas diga que é só tocar no botão.")
