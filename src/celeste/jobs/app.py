# -*- coding: utf-8 -*-
"""Jobs da Celeste — chamados pelo Cloud Scheduler (HTTP, OIDC) ou pela linha de comando.

  POST /jobs/carregar-base      diário 06:00   BigQuery → Firestore leads
  POST /jobs/disparos           a cada 30 min  templates conforme os ciclos (só no horário permitido)
  POST /jobs/espelho            21h e 00h      Firestore → BigQuery ia_atendimento
  POST /jobs/rotinas-consulta   de hora em hora lembretes da consulta agendada (C48/C24/CHOJ)
  POST /jobs/retornos           todo minuto    retorno combinado na hora exata pedida pelo lead (TR)

CLI:  python -m celeste.jobs.app carregar-base|disparos|espelho [--dry-run] [--forcar-horario] [--limite N]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from fastapi import FastAPI

import os
from datetime import datetime

from celeste.jobs import agenda_horarios, agendamentos_bi, base_leads, campanhas, disparos, espelho, fechamento_celeste, lembretes, passagens, relatorio_agendamentos, retornos, rotinas_consulta

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="Celeste · Jobs")


@app.get("/status")  # /healthz é interceptado pelo front-end do Google no Cloud Run
def healthz():
    return {"ok": True, "servico": "jobs"}


@app.post("/jobs/carregar-base")
def job_carregar_base(dry_run: bool = False):
    return base_leads.carregar(dry_run=dry_run)


@app.post("/jobs/disparos")
def job_disparos(dry_run: bool = False, limite: int | None = None):
    return disparos.rodar(dry_run=dry_run, limite=limite)


@app.post("/jobs/campanhas")
def job_campanhas():
    return campanhas.sincronizar()


@app.post("/jobs/lembretes")
def job_lembretes(dry_run: bool = False):
    return lembretes.rodar(os.environ.get("URL_ORQUESTRADOR", ""), dry_run=dry_run)


@app.post("/jobs/retornos")
def job_retornos(dry_run: bool = False, limite: int | None = None):
    """Retorno combinado na hora exata que o lead pediu (todo minuto, qualquer dia e hora). Decisão da clínica em 27/10/2026."""
    resumo = retornos.rodar(dry_run=dry_run, limite=limite)
    try:   # 14/12/2026 (clínica): atendimento encaminhado que voltou para a caixinha da Celeste é devolvido à equipe (a cada 5 min)
        resumo["passagens"] = passagens.conferir(dry_run=dry_run)
    except Exception as e:   # noqa: BLE001  (não derruba os retornos)
        logging.getLogger(__name__).error("conferência das passagens falhou: %s", str(e)[:200])
    try:   # 16/12/2026: erro do MarketZap ao trazer o atendimento para a Celeste → tenta de novo sozinha
        resumo["retentativas"] = passagens.retentar_bloqueios(os.environ.get("URL_ORQUESTRADOR", ""), dry_run=dry_run)
    except Exception as e:   # noqa: BLE001
        logging.getLogger(__name__).error("nova tentativa dos bloqueios falhou: %s", str(e)[:200])
    if datetime.now().minute % 10 == 0:   # 16/12/2026 (clínica): consulta agendada → atendimento fechado como "Sucesso" (a cada 10 min)
        try:
            resumo["agendados"] = passagens.fechar_agendados(dry_run=dry_run)
        except Exception as e:   # noqa: BLE001
            logging.getLogger(__name__).error("fechamento dos agendados falhou: %s", str(e)[:200])
    return resumo


@app.post("/jobs/conferir-passagens")
def job_conferir_passagens(dry_run: bool = False):
    return passagens.conferir(dry_run=dry_run)


@app.post("/jobs/rotinas-consulta")
def job_rotinas_consulta(dry_run: bool = False):
    """Lembretes da consulta agendada pela Celeste (C48, C24, CHOJ). Aprovado pela clínica em 26/10/2026."""
    return rotinas_consulta.rodar(dry_run=dry_run)


@app.post("/jobs/relatorio-agendamentos")
def job_relatorio_agendamentos(dry_run: bool = False):
    """Consultas marcadas no dia e no mês por 'marcado por', para os celulares de relatorio_agendamentos.destinatarios (11/12/2026)."""
    return relatorio_agendamentos.rodar(dry_run=dry_run)


@app.post("/jobs/agenda-horarios")
def job_agenda_horarios(dry_run: bool = False):
    """Horários livres e agendamentos da Dra. Luciana e do Dr. Lucas -> bronze.tisaude_agenda_horarios (18/12/2026)."""
    return agenda_horarios.rodar(dry_run=dry_run)


@app.post("/jobs/agendamentos-bi")
def job_agendamentos_bi(dry_run: bool = False):
    """Resumo Agendamentos pela regra do BI, 20h30 (17/12/2026)."""
    return agendamentos_bi.rodar(dry_run=dry_run)


@app.post("/jobs/fechamento-celeste")
def job_fechamento_celeste(dry_run: bool = False):
    """Fechamento da Celeste: 8h = dia anterior, 21h = parcial do dia (17/12/2026)."""
    return fechamento_celeste.rodar(dry_run=dry_run)


@app.post("/jobs/aquecer-cache")
def job_aquecer_cache():
    """Keep-alive do cache do prompt da Celeste: repassa ao orquestrador (privado) com token de identidade."""
    import requests
    from google.auth.transport.requests import Request as GRequest
    from google.oauth2 import id_token
    url = os.environ.get("URL_ORQUESTRADOR", "")
    tok = id_token.fetch_id_token(GRequest(), url)
    r = requests.post(f"{url}/aquecer-cache", headers={"Authorization": f"Bearer {tok}"}, timeout=300)
    r.raise_for_status()
    return r.json()


@app.post("/jobs/espelho")
def job_espelho():
    return espelho.rodar()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("job", choices=["carregar-base", "disparos", "espelho", "campanhas", "lembretes"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--forcar-horario", action="store_true")
    ap.add_argument("--limite", type=int)
    ap.add_argument("--apenas", help="disparos: só estes códigos, separados por vírgula (ex.: T1)")
    ap.add_argument("--sem-limite-diario", action="store_true", help="disparos: a cota é só --limite (uso manual)")
    a = ap.parse_args(argv)
    if a.job == "carregar-base":
        r = base_leads.carregar(dry_run=a.dry_run)
    elif a.job == "disparos":
        r = disparos.rodar(dry_run=a.dry_run, forcar_horario=a.forcar_horario, limite=a.limite,
                           apenas=set(a.apenas.split(",")) if a.apenas else None, sem_limite_diario=a.sem_limite_diario)
    elif a.job == "campanhas":
        r = campanhas.sincronizar()
    elif a.job == "lembretes":
        r = lembretes.rodar(os.environ.get("URL_ORQUESTRADOR", ""), forcar_horario=a.forcar_horario, dry_run=a.dry_run)
    else:
        r = espelho.rodar()
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
