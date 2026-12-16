# -*- coding: utf-8 -*-
"""Lead NOVO no número oficial (decisão da clínica, 14/12/2026).

O lead que acabou de chegar (primeiro atendimento do contato no MarketZap, caído no setor da recepção) e tem celular dos
finais da Celeste vai direto para ela, sem esperar as 24 h. O atendimento é o da Celeste de sempre (mesmo prompt, mesmas
regras, mesmos lembretes); a conversa nasce marcada `lead_novo` para a medição ficar separada dos Leads Perdidos.

Quem faz o quê:
- gateway: vê a mensagem de um número que a Celeste não conhece, guarda em `leads_novos_triagem/{telefone}` e chama o orquestrador;
- orquestrador (`/novo-lead`): confere no MarketZap e no TI Saúde se é mesmo lead novo (`avaliar`); se for, cria a conversa com
  as mensagens guardadas e responde (a resposta traz o atendimento para o setor da Celeste, como já acontece com o lead dela
  que volta a escrever); se não for, grava a recusa e não mexe em nada: o atendimento continua com a equipe;
- esteira (`jobs/disparos.py`): 24 h depois, sem consulta marcada, o lead entra na base de Leads Perdidos e recebe o T1 na
  MESMA conversa (`ao_entrar_na_esteira`); daí em diante conta no funil da Celeste como qualquer lead perdido.

Tudo desligado enquanto `mktzap.novos_leads.ativo` for false.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from celeste.comum import config, telefones

COLECAO = "leads_novos_triagem"
# desfecho da conversa de lead novo que vale como status do lead quando ele entra na base (a esteira respeita o recontato de cada um)
STATUS_SEM_DESFECHO = {"Em conversa", "Sem resposta (conversa)", "Não contatado", None, ""}


def cfg() -> dict:
    return (config.parametros().get("mktzap") or {}).get("novos_leads") or {}


def ativo() -> bool:
    return bool(cfg().get("ativo"))


def _numeros(telefone: str) -> set[str]:
    d = re.sub(r"\D", "", str(telefone or ""))
    return set(telefones.variantes(d)) | {d} if d else set()


def e_ensaio(telefone: str) -> bool:
    """Número de ensaio (o do responsável pelo projeto): passa pelo caminho do lead novo mesmo já sendo conhecido; conversa de teste."""
    return bool(_numeros(telefone) & {str(x) for x in (cfg().get("ensaio_numeros") or [])})


def finais() -> set[int]:
    """Os mesmos finais de celular da Celeste nos Leads Perdidos (`leads_perdidos.escopo_finais`); vazio = todos."""
    return set(config.escopo_finais())   # 16/12/2026: com data de início (`escopo_finais_agenda`): 0 a 9 desde 17/12/2026


def candidato(telefone: str, numeros_teste: Optional[set[str]] = None) -> bool:
    """Pode ser lead novo da Celeste? Só olha a configuração e o número (nada de MarketZap aqui: o gateway não pensa)."""
    c = cfg()
    if not c.get("ativo"):
        return False
    d = re.sub(r"\D", "", str(telefone or ""))
    if len(d) < 12 or not d.startswith("55"):   # só celular brasileiro com DDD
        return False
    if e_ensaio(d):
        return True
    so = {str(x) for x in (c.get("somente_numeros") or [])}
    if so and not (_numeros(d) & so):
        return False   # piloto: só os números listados
    if numeros_teste and (_numeros(d) & {str(x) for x in numeros_teste}):
        return False   # lista de teste tem gente da equipe (incidentes de 03/12 e 09/12/2026): nunca vira lead novo
    f = finais()
    return not f or int(d[-1]) in f


def evento_para_guardar(ev: dict) -> dict:
    """O que o gateway guarda de cada mensagem enquanto a triagem não decide (o suficiente para gravá-la depois na conversa)."""
    return {k: ev.get(k) for k in ("wamid", "tipo", "texto", "botao", "media_id", "mime", "contexto", "timestamp", "nome", "de")}


def avaliar(atendimento: Optional[dict], mensagens: list[dict], outros_atendimentos: list[dict], pacientes: list[dict],
            agora: Optional[datetime] = None, ensaio: bool = False) -> tuple[bool, str]:
    """É lead novo? `mensagens` no formato de `passagem.normalizar`; `outros_atendimentos` = os demais atendimentos do contato;
    `pacientes` = cadastros do TI Saúde com este celular. Devolve (aceito, motivo da recusa)."""
    c = cfg()
    agora = agora or datetime.now(timezone.utc)
    if not atendimento or atendimento.get("closed_at"):
        return False, "sem atendimento aberto no MarketZap"
    setor = int(atendimento.get("sector_id") or 0)
    mk = config.parametros().get("mktzap") or {}
    if setor in {int(x) for x in (mk.get("setores_protegidos") or [])}:
        return False, f"atendimento em setor protegido ({setor})"
    entrada = {int(x) for x in (c.get("setores_entrada") or [])}
    if setor != int(mk.get("setor_celeste_id") or 0) and entrada and setor not in entrada:
        return False, f"atendimento fora do setor de entrada ({setor})"
    if any(m.get("quem") == "atendente" for m in mensagens):
        return False, "alguém da equipe já respondeu neste atendimento"
    if ensaio:
        return True, ""
    usuario_celeste = int(mk.get("usuario_celeste_id") or 0)
    operador = atendimento.get("operator_assigned_id")
    if operador and int(operador) != usuario_celeste and not c.get("assumir_com_operador", True):
        return False, f"atendimento já tem responsável ({operador})"
    if outros_atendimentos:
        return False, "contato já teve atendimento antes (não é o primeiro contato)"
    if pacientes:
        return False, "celular já é de paciente no TI Saúde"
    return True, ""


def pode_conferir(triagem: dict, agora: datetime) -> bool:
    """A conferência do lead novo roda uma vez só: triagem pendente e sem outra tarefa conferindo agora (14/12/2026, final 3231:
    duas mensagens seguidas criaram duas conversas). Reserva com mais de 3 minutos é de tarefa que morreu."""
    desde = (triagem or {}).get("conferindo_desde")
    return (triagem or {}).get("decisao") == "pendente" and not (isinstance(desde, datetime) and agora - desde < timedelta(minutes=3))


def conversa_do_lead_novo(db, celular: str) -> Optional[tuple[str, dict]]:
    """A conversa de lead novo deste celular no número oficial (a mais recente), para a esteira continuar nela."""
    melhor: Optional[tuple[str, dict]] = None
    for n in _numeros(celular):
        for c in db.collection("conversas").where("contato", "==", n).stream():
            d = c.to_dict() or {}
            if not d.get("lead_novo") or d.get("teste") or (d.get("canal") or "meta") != "mktzap":
                continue
            if melhor is None or str(d.get("criado_em") or "") > str(melhor[1].get("criado_em") or ""):
                melhor = (c.id, d)
    return melhor


def ao_entrar_na_esteira(conv_id: str, conv: dict, agora: datetime, horas_em_conversa: float = 23.5) -> tuple[dict, Optional[str]]:
    """Lead novo que completou 24 h sem agendar e entrou na base de Leads Perdidos. Devolve (campos para leads/{celular}, motivo
    para pular AGORA ou None = segue para o T1). O lead passa a apontar para a conversa que ele já tem com a Celeste."""
    campos: dict[str, Any] = {"conversa_id": conv_id, "canal_esteira": "mktzap", "lead_novo": True}
    status = conv.get("status")
    ultima = conv.get("ultima_msg_lead_em")
    if conv.get("opt_out"):
        campos.update({"opt_out": True, "status_ia": "Não quer (opt-out)"})
        return campos, "lead_novo_opt_out"
    if status not in STATUS_SEM_DESFECHO:
        # a conversa já teve desfecho (Irá nos retornar, Achou caro, Encaminhado à recepção, Não é lead…): vale o recontato desse status
        campos["status_ia"] = status
        if isinstance(ultima, datetime):
            campos["ultima_msg_lead_em"] = ultima
        return campos, "lead_novo_com_desfecho"
    if isinstance(ultima, datetime) and agora - ultima < timedelta(hours=horas_em_conversa):
        return campos, "lead_novo_em_conversa"   # ainda falando com a Celeste (janela aberta): nada de template por cima
    return campos, None
