# -*- coding: utf-8 -*-
"""Fechamento diário da Celeste (17/12/2026, pedido da Tecnologia).

Às 8h: fechamento do dia anterior. Às 21h: parcial do dia. Vai, pelo número antigo, para `relatorio_agendamentos.destinatarios`
(texto livre: só chega com a janela de 24 h aberta, como o relatório de horário).

  • Agendamentos da Celeste: mesma conta do relatório de horário (`relatorio_agendamentos.calcular`: base do Power BI + TI Saúde ao vivo,
    dia original de marcação, remarcação no mesmo dia = 1, vale a última), abertos em lead novo × lead +24h e por médico
    (procedimento 5 = Dra. Luciana, 264 = Dr. Lucas; o que não está ao vivo sai de `gold.atendimentos.medico`).
  • Leads novos: conversas com `lead_novo_em` no dia (sem teste). Responderam = o lead escreveu depois da 1ª mensagem da Celeste.
  • Cohort = agendamentos de lead novo do dia / leads novos do dia.
  • Encaminhados à recepção: coleção `encaminhamentos` no dia (todas as conversas da Celeste), com os motivos.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from celeste.comum import config
from celeste.jobs import relatorio_agendamentos as ra

log = logging.getLogger("fechamento_celeste")
FUSO = ra.FUSO
MEDICO_POR_PROC = {5: "Luciana", 264: "Lucas"}
MOTIVOS = {"pediu_pessoa": "Pediu para falar com uma pessoa", "paciente_em_tratamento": "Paciente em tratamento",
           "reclamacao_reembolso": "Reclamação / reembolso", "compra_produtos": "Compra de produtos"}


def dia_e_tipo(agora: datetime) -> tuple[date, bool]:
    """(dia, é_fechamento). Antes do meio-dia fecha o dia anterior; depois é a parcial do dia."""
    local = agora.astimezone(FUSO)
    return ((local - timedelta(days=1)).date(), True) if local.hour < 12 else (local.date(), False)


def _medicos(bq, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    from google.cloud import bigquery
    q = f"""SELECT id, ANY_VALUE(medico) m FROM `{ra.PROJETO}.gold.atendimentos` WHERE id IN UNNEST(@ids) GROUP BY id"""
    out = {}
    for r in bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("ids", "INT64", ids)])).result():
        m = str(r.m or "").upper()
        out[int(r.id)] = "Lucas" if "LUCAS" in m else "Luciana" if "LUCIANA" in m else "Outro"
    return out


def medico(c: dict, base: dict[int, str]) -> str:
    try:
        p = int(c.get("proc") or 0)
    except (TypeError, ValueError):
        p = 0
    return MEDICO_POR_PROC.get(p) or base.get(int(c["id"])) or "Outro"


def _leads_novos(db, dia: date, testes: set[str]) -> tuple[int, int]:
    from google.cloud import firestore
    ini = datetime(dia.year, dia.month, dia.day, tzinfo=FUSO)
    fim = ini + timedelta(days=1)
    total = resp = 0
    q = db.collection("conversas").where(filter=firestore.FieldFilter("lead_novo_em", ">=", ini)).where(filter=firestore.FieldFilter("lead_novo_em", "<", fim))
    for d in q.stream():
        x = d.to_dict() or {}
        if x.get("teste") or str(x.get("contato") or "") in testes:
            continue
        total += 1
        p = x.get("primeira_msg_celeste_em")
        if p and any((m.to_dict() or {}).get("direcao") == "lead"
                     for m in d.reference.collection("mensagens").where(filter=firestore.FieldFilter("recebido_em", ">", p)).limit(3).stream()):
            resp += 1
    return total, resp


def _encaminhados(db, dia: date, testes: set[str]) -> Counter:
    from google.cloud import firestore
    ini = datetime(dia.year, dia.month, dia.day, tzinfo=FUSO)
    fim = ini + timedelta(days=1)
    q = db.collection("encaminhamentos").where(filter=firestore.FieldFilter("em", ">=", ini)).where(filter=firestore.FieldFilter("em", "<", fim))
    vistos, motivos = set(), Counter()
    for d in q.stream():
        x = d.to_dict() or {}
        if str(x.get("contato") or "") in testes or x.get("conversa_id") in vistos:
            continue
        vistos.add(x.get("conversa_id"))
        motivos[str(x.get("motivo") or "outro")] += 1
    return motivos


def _pct(a: int, b: int) -> str:
    return (f"{100 * a / b:.1f}%".replace(".", ",")) if b else "—"


def montar(dia: date, fechamento: bool, agora: datetime, celeste: list[dict], meds: dict[int, str], novos: int, resp: int, motivos: Counter) -> str:
    hoje = [c for c in celeste if c["dia"] == dia]
    mes = [c for c in celeste if c["dia"].month == dia.month and c["dia"] <= dia]
    def medicos(lst):
        m = Counter(medico(c, meds) for c in lst)
        txt = f"Dra. Luciana: {m.get('Luciana', 0)} | Dr. Lucas: {m.get('Lucas', 0)}"
        return txt + (f" | Outros: {m['Outro']}" if m.get("Outro") else "")
    n_hoje = [c for c in hoje if c["lead_novo"]]
    n_mes = [c for c in mes if c["lead_novo"]]
    cab = (f"Fechamento dia anterior ({dia.strftime('%d/%m/%Y')}):" if fechamento
           else f"Parcial do dia ({dia.strftime('%d/%m/%Y')}, até {agora.astimezone(FUSO).strftime('%Hh%M')}):")
    enc = sum(motivos.values())
    mot = "; ".join(f"{MOTIVOS.get(k, k.replace('_', ' ').capitalize())} ({v})" for k, v in motivos.most_common()) or "—"
    m_novos = Counter(medico(c, meds) for c in n_hoje)
    return "\n".join([
        cab,
        f"Total de Agendamentos Celeste: {len(hoje)}",
        f"Sendo, {len(n_hoje)} de Leads Novos e {len(hoje) - len(n_hoje)} Leads +24h",
        medicos(hoje),
        "", "",
        f"Leads Novos: {novos}",
        f"Responderam (continuaram a conversa após primeira mensagem): {resp}",
        f"Agendamentos: {len(n_hoje)} (Dra. Luciana {m_novos.get('Luciana', 0)} | Dr. Lucas {m_novos.get('Lucas', 0)})",
        f"Cohort: {_pct(len(n_hoje), novos)} ({len(n_hoje)} agendados / {novos} novos leads)",
        "",
        f"Encaminhados a recepção: {enc}",
        f"Motivos de encaminhamento: {mot}",
        "",
        f"Acumulado {ra.MESES[dia.month - 1].capitalize()} Celeste: {len(mes)}",
        f"Sendo, {len(n_mes)} de Leads Novos e {len(mes) - len(n_mes)} Leads +24h",
        medicos(mes)])


def rodar(dry_run: bool = False, agora: datetime | None = None) -> dict:
    c = ra._cfg()
    if not c.get("ativo", False):
        return {"ignorado": "relatorio_agendamentos.ativo = false"}
    from google.cloud import bigquery, firestore
    from celeste.ferramentas import meta, tisaude
    agora = agora or datetime.now(timezone.utc)
    dia, fechamento = dia_e_tipo(agora)
    bq = bigquery.Client(project=config.PROJETO_GCP)
    db = firestore.Client(project=config.PROJETO_GCP)
    r = ra.calcular(dia, tisaude.TiSaude(), bq, c)
    celeste = r.get("celeste") or []
    meds = _medicos(bq, [x["id"] for x in celeste if int(x.get("proc") or 0) not in MEDICO_POR_PROC])
    at = (db.collection("config").document("atendimento").get().to_dict() or {})
    testes = {str(x) for x in (at.get("numeros_teste") or [])} | {str(x) for x in (config.parametros().get("ia", {}).get("numeros_teste") or [])}
    novos, resp = _leads_novos(db, dia, testes)
    texto = montar(dia, fechamento, agora, celeste, meds, novos, resp, _encaminhados(db, dia, testes))
    resumo = {"dia": dia.isoformat(), "fechamento": fechamento, "texto": texto, "enviados": 0, "erros": [], "dry_run": dry_run}
    if dry_run:
        return resumo
    mt = meta.Meta()
    for numero in c.get("destinatarios") or []:
        try:
            mt.enviar_texto(str(numero), texto)
            resumo["enviados"] += 1
        except Exception as e:   # noqa: BLE001  — janela de 24 h fechada
            log.warning("fechamento da Celeste não enviado para o final %s: %s", str(numero)[-4:], str(e)[:300])
            resumo["erros"].append({"final": str(numero)[-4:], "erro": str(e)[:300]})
    return resumo
