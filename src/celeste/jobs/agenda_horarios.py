# -*- coding: utf-8 -*-
"""Disponibilidade da agenda da Dra. Luciana e do Dr. Lucas → `bronze.tisaude_agenda_horarios` (18/12/2026, pedido da Tecnologia).

Uma linha por HORÁRIO LIVRE (grade do TI Saúde ainda sem ninguém) e uma linha por AGENDAMENTO (qualquer status), por dia, de hoje
até `DIAS_A_FRENTE` dias. Dias do recesso (parametros.yaml → clinica.recesso_fim_de_ano) ficam fora.

  • Livres: `GET /rest/agenda/horasDisponiveis/{id_usuario}?data=` (API do Paciente; já desconta os ocupados).
  • Agendamentos: `GET /agenda/{idCalendario}?dataInicio&dataFim` com o nome do procedimento de `GET /procedimentos`.
  • status / status_descricao: classificação da documentação da API (0 Marcado, 1 Em espera, 2 Atendido, 3 Confirmado,
    4 Solicitado, 5 Em atendimento, -1 Falta, -2 Desmarcado). Livre = status NULL, situacao 'Livre'.
  • ocupa_horario: Livre = FALSE; Falta e Desmarcado = FALSE (liberam o horário, que volta como Livre); demais = TRUE.
  • tipo: Consulta (procedimento com "CONSULTA": Dra. Luciana ou equipe médica), Retorno, Avaliação ou Outro.
Só leitura no TI Saúde. A tabela é reescrita inteira a cada execução (foto da agenda no momento de `atualizado_em`).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from celeste.comum import config
from celeste.ferramentas.tisaude import BASE, STATUS, TiSaude, profissionais

log = logging.getLogger("agenda_horarios")
FUSO = ZoneInfo("America/Sao_Paulo")
DIAS_A_FRENTE = 120
TABELA = "bronze.tisaude_agenda_horarios"
DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
NOMES = {"dra_luciana": "Dra. Luciana", "dr_lucas": "Dr. Lucas"}

SCHEMA = [
    ("data", "DATE"), ("dia_semana", "STRING"), ("hora", "STRING"), ("profissional", "STRING"), ("id_calendario", "INT64"),
    ("situacao", "STRING"), ("ocupa_horario", "BOOL"), ("tipo", "STRING"), ("procedimento", "STRING"), ("id_procedimento", "INT64"),
    ("status", "INT64"), ("status_descricao", "STRING"), ("id_agendamento", "INT64"), ("id_paciente", "INT64"),
    ("marcado_por", "STRING"), ("marcacao", "DATETIME"), ("atualizado_em", "TIMESTAMP"),
]


def recesso() -> Optional[tuple[date, date]]:
    """(primeiro dia fechado, último dia fechado) ou None."""
    r = (config.parametros().get("clinica") or {}).get("recesso_fim_de_ano") or {}
    if not r.get("ultimo_dia_atendimento") or not r.get("retorno"):
        return None
    return (date.fromisoformat(r["ultimo_dia_atendimento"]) + timedelta(days=1),
            date.fromisoformat(r["retorno"]) - timedelta(days=1))


def tipo_procedimento(nome: Optional[str]) -> str:
    n = (nome or "").upper()
    if "CONSULTA" in n:
        return "Consulta"
    if "RETORNO" in n:
        return "Retorno"
    if "AVALIA" in n:
        return "Avaliação"
    return "Outro"


def montar_linhas(livres: dict, agendamentos: dict, nomes_proc: dict, calendarios: dict, dias: list[date],
                  agora: datetime) -> list[dict]:
    """livres[(pid, data_iso)] = ['HH:MM:SS', ...]; agendamentos[pid] = itens do GET /agenda."""
    dias_ok = {d.isoformat() for d in dias}
    linhas = []
    base = lambda d, pid: {"data": d, "dia_semana": DIAS_SEMANA[date.fromisoformat(d).weekday()], "profissional": NOMES.get(pid, pid),
                           "id_calendario": calendarios[pid], "atualizado_em": agora.isoformat()}
    for (pid, d), horas in livres.items():
        if d not in dias_ok:
            continue
        for h in horas:
            linhas.append({**base(d, pid), "hora": str(h)[:5], "situacao": "Livre", "ocupa_horario": False, "tipo": None,
                           "procedimento": None, "id_procedimento": None, "status": None, "status_descricao": None,
                           "id_agendamento": None, "id_paciente": None, "marcado_por": None, "marcacao": None})
    for pid, itens in agendamentos.items():
        for a in itens:
            d = a.get("data")
            if d not in dias_ok or a.get("deletado"):
                continue
            st = a.get("status")
            st = int(st) if st is not None else None
            proc = nomes_proc.get(int(a.get("idProcedimento") or 0))
            marc = a.get("marcacao")
            linhas.append({**base(d, pid), "hora": str(a.get("hora") or "")[:5] or None, "situacao": "Agendado",
                           "ocupa_horario": st not in (-1, -2), "tipo": tipo_procedimento(proc), "procedimento": proc,
                           "id_procedimento": int(a["idProcedimento"]) if a.get("idProcedimento") else None,
                           "status": st, "status_descricao": STATUS.get(st), "id_agendamento": a.get("id"),
                           "id_paciente": a.get("idPcte"), "marcado_por": a.get("marcadopor") or None,
                           "marcacao": marc.replace(" ", "T") if marc else None})
    linhas.sort(key=lambda r: (r["data"], r["profissional"], r["hora"] or "", r["situacao"]))
    return linhas


def rodar(dry_run: bool = False, dias_a_frente: int = DIAS_A_FRENTE) -> dict:
    agora = datetime.now(timezone.utc)
    hoje = agora.astimezone(FUSO).date()
    fim = hoje + timedelta(days=dias_a_frente)
    rec = recesso()
    dias = [hoje + timedelta(days=i) for i in range((fim - hoje).days + 1)]
    dias = [d for d in dias if not (rec and rec[0] <= d <= rec[1])]
    t = TiSaude()
    profs = profissionais()
    nomes_proc = {int(p["id"]): p.get("tipo") for p in t._req("GET", "/procedimentos")}
    livres, agendamentos = {}, {}
    for pid, pr in profs.items():
        agendamentos[pid] = t._req("GET", f"/agenda/{pr.id_calendario}", params={"dataInicio": hoje.isoformat(), "dataFim": fim.isoformat()})
        for d in dias:
            r = t.http.get(f"{BASE}/rest/agenda/horasDisponiveis/{pr.id_usuario}", params={"hash": t.hash_pac, "data": d.isoformat()}, timeout=60)
            livres[(pid, d.isoformat())] = sorted(x["horario"] for x in r.json()) if r.status_code == 200 else []
    linhas = montar_linhas(livres, agendamentos, nomes_proc, {k: v.id_calendario for k, v in profs.items()}, dias, agora)
    resumo = {"linhas": len(linhas), "livres": sum(r["situacao"] == "Livre" for r in linhas),
              "agendados": sum(r["situacao"] == "Agendado" for r in linhas), "de": hoje.isoformat(), "ate": fim.isoformat()}
    if dry_run:
        return {**resumo, "dry_run": True}
    from google.cloud import bigquery
    bq = bigquery.Client(project=config.PROJETO_GCP)
    job = bq.load_table_from_json(linhas, f"{config.PROJETO_GCP}.{TABELA}", job_config=bigquery.LoadJobConfig(
        schema=[bigquery.SchemaField(n, tp) for n, tp in SCHEMA], write_disposition="WRITE_TRUNCATE"))
    job.result()
    log.info("agenda_horarios: %s", resumo)
    return resumo
