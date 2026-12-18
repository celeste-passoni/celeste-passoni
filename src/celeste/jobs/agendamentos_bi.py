# -*- coding: utf-8 -*-
"""Resumo "Agendamentos" pela REGRA DO BI (17/12/2026, pedido da Tecnologia: "esse total deve utilizar a mesma regra do BI, sempre").

18/12/2026 (Tecnologia): às 2h e às 6h, com o DIA ANTERIOR (as bases da clínica passaram a atualizar à meia-noite). Antes: 20h30. Pelo número antigo, para `relatorio_agendamentos.destinatarios` (texto livre: só chega com a janela de 24 h aberta).

  • Leads Novos: celulares distintos da gold.leads criados no dia (DATE(created_at), como o Power BI: a medida [Leads]).
  • Total de Agendamentos: gold.atendimentos, tipo_agendamento_novo = 'Consulta', DATE(marcacao) = dia (todas as atendentes, com
    remarcações), a mesma régua da Eficiência 1 / gold.leads_agendamento_por_janela. Marc. Fluxo = total ÷ leads do dia.
  • Celeste: os mesmos agendamentos com marcadopor "Celeste…". Leads Novos Celeste = desses, os de celular que entrou na gold.leads
    no mesmo dia (Cohort D0 = ÷ leads do dia).
  • Marcação Fluxo por janela: gold.leads_agendamento_por_janela (a tabela do Power BI, página Eficiência 1: Temporal),
    SUM(leads_agendados) ÷ SUM(leads_criados) por janela (medida "Efici Marcacao"). "Hoje" = Marc. Fluxo do total do dia.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from celeste.comum import config

log = logging.getLogger("agendamentos_bi")
FUSO = ZoneInfo("America/Sao_Paulo")
MESES = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
JANELAS = [("05du", "05du"), ("10du", "10du"), ("20du", "20du"), ("Mês Atual", "Mês atual")]

SQL_DIA = """
WITH ag AS (
  SELECT id, marcadopor, RIGHT(REGEXP_REPLACE(COALESCE(celular_sem_ddd, ''), r'[^0-9]', ''), 8) f8
  FROM `{p}.gold.atendimentos` WHERE DATE(marcacao) = @d AND tipo_agendamento_novo = 'Consulta'),
le AS (SELECT DISTINCT RIGHT(REGEXP_REPLACE(COALESCE(celular_sem_ddd, ''), r'[^0-9]', ''), 8) f8
       FROM `{p}.gold.leads` WHERE DATE(created_at) = @d)
SELECT (SELECT COUNT(*) FROM ag) total,
       (SELECT COUNT(*) FROM ag WHERE LOWER(marcadopor) LIKE 'celeste%') celeste,
       (SELECT COUNT(*) FROM ag WHERE LOWER(marcadopor) LIKE 'celeste%' AND f8 IN (SELECT f8 FROM le WHERE f8 <> '')) celeste_novos,
       (SELECT COUNT(DISTINCT celular_sem_ddd) FROM `{p}.gold.leads` WHERE DATE(created_at) = @d) leads
"""
SQL_JANELAS = "SELECT janela, SAFE_DIVIDE(SUM(leads_agendados), SUM(leads_criados)) t FROM `{p}.gold.leads_agendamento_por_janela` GROUP BY 1"


def pct(a: float | None, b: float | None = None) -> str:
    v = (a / b if b else None) if b is not None else a
    return "—" if v is None else f"{100 * v:.1f}%".replace(".", ",")


def montar(dia: date, n: dict, janelas: dict) -> str:
    leads = n.get("leads") or 0
    linhas = [
        f"Agendamentos | {dia.day:02d} {MESES[dia.month - 1]}",
        f"Leads Novos: {leads}",
        f"Total de Agendamentos: {n.get('total', 0)} (Marc. Fluxo: {pct(n.get('total', 0), leads)})",
        f"Total de Agendamentos Celeste: {n.get('celeste', 0)} (Marc. Fluxo: {pct(n.get('celeste', 0), leads)})",
        f"Agendamentos Leads Novos Celeste: {n.get('celeste_novos', 0)} (Cohort D0: {pct(n.get('celeste_novos', 0), leads)})",
        "",
        "Marcação Fluxo:",
        f"Hoje: {pct(n.get('total', 0), leads)}",
    ]
    linhas += [f"{rotulo}: {pct(janelas.get(chave))}" for chave, rotulo in JANELAS]
    return "\n".join(linhas)


def calcular(bq, dia: date) -> tuple[dict, dict]:
    from google.cloud import bigquery
    p = config.PROJETO_GCP
    job = bq.query(SQL_DIA.format(p=p), job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("d", "DATE", dia.isoformat())]))
    n = dict(list(job.result())[0])
    janelas = {r.janela: r.t for r in bq.query(SQL_JANELAS.format(p=p)).result()}
    return n, janelas


def dia_do_resumo(agora: datetime) -> date:
    """Antes do meio-dia o resumo é do dia anterior (rodadas das 2h e das 6h); depois, do próprio dia."""
    local = agora.astimezone(FUSO)
    return local.date() - timedelta(days=1) if local.hour < 12 else local.date()


def rodar(dry_run: bool = False, agora: datetime | None = None) -> dict:
    c = dict(config.parametros().get("relatorio_agendamentos") or {})
    if not c.get("ativo", False):
        return {"ignorado": "relatorio_agendamentos.ativo = false"}
    from google.cloud import bigquery
    from celeste.ferramentas import meta
    agora = agora or datetime.now(timezone.utc)
    dia = dia_do_resumo(agora)
    n, janelas = calcular(bigquery.Client(project=config.PROJETO_GCP), dia)
    texto = montar(dia, n, janelas)
    resumo = {"dia": dia.isoformat(), "texto": texto, "enviados": 0, "erros": [], "dry_run": dry_run}
    if dry_run:
        return resumo
    mt = meta.Meta()
    for numero in c.get("destinatarios") or []:
        try:
            mt.enviar_texto(str(numero), texto)
            resumo["enviados"] += 1
        except Exception as e:   # noqa: BLE001  — janela de 24 h fechada
            log.warning("resumo de agendamentos não enviado para o final %s: %s", str(numero)[-4:], str(e)[:300])
            resumo["erros"].append({"final": str(numero)[-4:], "erro": str(e)[:300]})
    return resumo
