# -*- coding: utf-8 -*-
"""Relatório de agendamentos de CONSULTA por "marcado por" (11/12/2026, pedido da Tecnologia).

De hora em hora (10h às 00h) a Celeste manda, pelo número antigo, para os celulares de `relatorio_agendamentos.destinatarios`:
  • as consultas marcadas NO DIA, por quem marcou;
  • o acumulado do MÊS, por quem marcou;
  • as da Maria Fernanda abertas por frente (Perdidos, Canceladas, Orçamento…).

De onde vem cada número:
  • DIA: lido na hora do TI Saúde (`GET /agenda`, todas as agendas, de hoje em diante), procedimentos de consulta (Dra. Luciana e
    equipe médica). O TI Saúde troca a data de marcação quando o agendamento é editado (remarcação, confirmação), então o que já
    existia no BigQuery com data anterior NÃO conta como novo. Paciente de teste (nome com TESTE) fica fora.
  • MÊS: `gold.atendimentos` do dia 1º até ontem (a mesma base do Power BI, atualizada de madrugada) + o dia lido na hora.
  • FRENTE da Maria Fernanda: a mesma regra do funil (frente em que o contato estava na data da marcação, com 7 dias de
    tolerância; fora de qualquer lista = Perdidos), aplicada só às CONSULTAS. `gold.resgate_metricas_diarias` conta também os
    procedimentos que ela marca (ex.: 10/12/2026, uma intradermoterapia na frente Orçamento), por isso não é usada aqui.

É texto livre: só chega com a janela de 24 h aberta (o destinatário precisa ter escrito para o número nas últimas 24 h).
A rodada da meia-noite fecha o dia anterior.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from celeste.comum import config

log = logging.getLogger("relatorio_agendamentos")
FUSO = ZoneInfo("America/Sao_Paulo")
PROJETO = "vertical-theory-489419-a7"
PROCEDIMENTOS_API = (5, 264)   # 5 = consulta Dra. Luciana; 264 = consulta equipe médica
PROCEDIMENTOS_GOLD = ("PC - CONSULTA DRA. LUCIANA", "PC - CONSULTA EQUIPE MÉDICA")
_TESTE = re.compile(r"\bTESTE\b", re.I)
_COMPOSTOS = {"maria", "ana", "joão", "joao", "josé", "jose"}
_PRIORIDADE_FRENTE = {"Inativos": 1, "Canceladas": 2, "Orcamento": 3, "Perdidos IA": 4}
_ROTULO_FRENTE = {"Orcamento": "Orçamento", "Perdidos IA": "Perdidos"}
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _cfg() -> dict:
    return dict(config.parametros().get("relatorio_agendamentos") or {})


def dia_do_relatorio(agora: datetime) -> date:
    """Antes das 4h o relatório fecha o dia anterior (a rodada da meia-noite)."""
    local = agora.astimezone(FUSO)
    return (local - timedelta(days=1)).date() if local.hour < 4 else local.date()


def chave(nome: str | None) -> str:
    return " ".join(str(nome or "").split()).casefold()


def apelidos(nomes: list[str]) -> dict[str, str]:
    """Nome curto para a mensagem: 1º nome ("Maria Fernanda" quando o 1º é Maria/Ana/João/José); se dois ficarem iguais, 1º + último."""
    def curto(n: str) -> str:
        p = n.split()
        if not p:
            return "Sem nome"
        return " ".join(p[:2]) if p[0].casefold() in _COMPOSTOS and len(p) > 1 else p[0]
    base = {n: curto(n) for n in nomes}
    repetidos = {a for a, k in Counter(base.values()).items() if k > 1}
    return {n: (f"{n.split()[0]} {n.split()[-1]}" if a in repetidos and len(n.split()) > 1 else a) for n, a in base.items()}


def frente_vigente(periodos: list[dict], dia: date) -> str:
    """Mesma regra do funil (FRENTE_VIGENTE): na lista naquele dia; senão, até 7 dias depois de sair dela; período mais recente primeiro;
    empate pela ordem de frentes. Fora de qualquer lista = Perdidos. 'Perdidos IA' de uma atendente humana conta como Perdidos."""
    validos = [p for p in periodos if p["ini"] <= dia <= p["fim"] + timedelta(days=7)]
    if not validos:
        return "Perdidos"
    validos.sort(key=lambda p: (0 if dia <= p["fim"] else 1, -p["ini"].toordinal(), _PRIORIDADE_FRENTE.get(p["frente"], 5)))
    f = validos[0]["frente"]
    return _ROTULO_FRENTE.get(f, f)


# ---------------------------------------------------------------------------------------------------------------- leitura
def _marcados_no_dia(ts, dia: date, dias_a_frente: int) -> list[dict]:
    ag = ts._req("GET", "/agenda", params={"dataInicio": dia.isoformat(), "dataFim": (dia + timedelta(days=dias_a_frente)).isoformat()}) or []
    return [a for a in ag if a.get("idProcedimento") in PROCEDIMENTOS_API and str(a.get("marcacao") or "")[:10] == dia.isoformat()
            and not a.get("deletado")]


def _ja_existiam(bq, ids: list[int], dia: date) -> set[int]:
    """Agendamentos que o BigQuery já conhecia com data de marcação anterior: foram editados hoje, não marcados hoje."""
    if not ids:
        return set()
    q = (f"SELECT id FROM `{PROJETO}.gold.atendimentos` WHERE id IN ({','.join(str(int(i)) for i in ids)}) "
         f"AND DATE(marcacao) < DATE '{dia.isoformat()}'")
    return {int(r.id) for r in bq.query(q).result()}


def _mes_ate_ontem(bq, dia: date) -> dict[str, int]:
    q = f"""SELECT marcadopor, COUNT(*) n FROM `{PROJETO}.gold.atendimentos`
            WHERE DATE(marcacao) >= DATE '{dia.replace(day=1).isoformat()}' AND DATE(marcacao) < DATE '{dia.isoformat()}'
              AND tipo_procedimento IN UNNEST(@procs) AND NOT REGEXP_CONTAINS(UPPER(COALESCE(nome, '')), r'\\bTESTE\\b')
              AND marcadopor IS NOT NULL
            GROUP BY 1"""
    from google.cloud import bigquery
    job = bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("procs", "STRING", list(PROCEDIMENTOS_GOLD))]))
    return {r.marcadopor: int(r.n) for r in job.result()}


def _frentes_mes_ate_ontem(bq, dia: date, colaborador: str) -> dict[str, int]:
    """Consultas do mês (até ontem) marcadas por `colaborador`, pela frente em que o contato estava na data da marcação."""
    inicio = dia.replace(day=1)
    q = f"""SELECT DATE(marcacao) d, RIGHT(REGEXP_REPLACE(COALESCE(celular_sem_ddd, ''), r'[^0-9]', ''), 8) f FROM `{PROJETO}.gold.atendimentos`
            WHERE DATE(marcacao) >= DATE '{inicio.isoformat()}' AND DATE(marcacao) < DATE '{dia.isoformat()}'
              AND tipo_procedimento IN UNNEST(@procs) AND NOT REGEXP_CONTAINS(UPPER(COALESCE(nome, '')), r'\\bTESTE\\b')
              AND UPPER(marcadopor) LIKE @colab"""
    from google.cloud import bigquery
    job = bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[
        bigquery.ArrayQueryParameter("procs", "STRING", list(PROCEDIMENTOS_GOLD)),
        bigquery.ScalarQueryParameter("colab", "STRING", colaborador.upper() + "%")]))
    linhas = [(r.d, r.f) for r in job.result()]
    periodos = _periodos_por_contato(bq, [f for _, f in linhas], dia, desde=inicio)
    out: Counter = Counter()
    for d, f in linhas:
        out[frente_vigente(periodos.get(f, []), d)] += 1
    return dict(out)


def _periodos_por_contato(bq, finais8: list[str], dia: date, desde: date | None = None) -> dict[str, list[dict]]:
    """Períodos (frente, 1ª e última execução no mês) de cada contato nas listas de resgate, pelos 8 últimos dígitos do celular."""
    finais8 = sorted({f for f in finais8 if len(f) == 8})
    if not finais8:
        return {}
    q = f"""SELECT RIGHT(REGEXP_REPLACE(contato, r'[^0-9]', ''), 8) f, frente, MIN(data_execucao) ini, MAX(data_execucao) fim
            FROM `{PROJETO}.automacoes.resgate_leads_diario`
            WHERE data_execucao >= DATE '{((desde or dia) - timedelta(days=62)).isoformat()}' AND data_execucao <= DATE '{dia.isoformat()}'
              AND RIGHT(REGEXP_REPLACE(contato, r'[^0-9]', ''), 8) IN UNNEST(@finais)
            GROUP BY 1, 2, DATE_TRUNC(data_execucao, MONTH)"""
    from google.cloud import bigquery
    job = bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("finais", "STRING", finais8)]))
    out: dict[str, list[dict]] = {}
    for r in job.result():
        out.setdefault(r.f, []).append({"frente": r.frente, "ini": r.ini, "fim": r.fim})
    return out


def _base_desatualizada(bq, dia: date) -> date | None:
    """A base do Power BI roda de madrugada. Se a última carga é anterior ao dia do relatório, o acumulado está sem o(s) último(s) dia(s)."""
    try:
        mod = bq.get_table(f"{PROJETO}.gold.atendimentos").modified.astimezone(FUSO).date()
        return mod if mod < dia else None
    except Exception as e:   # noqa: BLE001
        log.warning("não consegui ler a data de atualização de gold.atendimentos: %s", e)
        return None


# ---------------------------------------------------------------------------------------------------------------- cálculo
def calcular(dia: date, ts, bq, c: dict | None = None) -> dict:
    c = c or _cfg()
    colab_frentes = c.get("abrir_por_frente", "Maria Fernanda")
    linhas = _marcados_no_dia(ts, dia, int(c.get("dias_a_frente", 240)))
    antigos = _ja_existiam(bq, [a["id"] for a in linhas], dia)
    hoje: Counter = Counter()
    frentes_hoje: Counter = Counter()
    pacientes: dict[int, dict] = {}
    novos = []
    for a in linhas:
        if int(a["id"]) in antigos:
            continue
        pid = a.get("idPcte")
        if pid not in pacientes:
            try:
                pacientes[pid] = ts.dados_paciente(int(pid)) or {}
            except Exception as e:   # noqa: BLE001
                log.warning("relatório: não li o paciente %s: %s", pid, e)
                pacientes[pid] = {}
        if _TESTE.search(str(pacientes[pid].get("nome") or "")):
            continue
        novos.append(a)
        hoje[str(a.get("marcadopor") or "Sem nome").strip()] += 1
    da_colab = [a for a in novos if chave(a.get("marcadopor")).startswith(chave(colab_frentes))]
    if da_colab:
        fim8 = {a["id"]: re.sub(r"\D", "", str(pacientes[a.get("idPcte")].get("celular") or ""))[-8:] for a in da_colab}
        periodos = _periodos_por_contato(bq, list(fim8.values()), dia)
        for a in da_colab:
            frentes_hoje[frente_vigente(periodos.get(fim8[a["id"]], []), dia)] += 1
    mes: Counter = Counter()
    nomes: dict[str, str] = {}   # chave → nome como aparece (o do dia tem prioridade)
    for n, q in _mes_ate_ontem(bq, dia).items():
        mes[chave(n)] += q
        nomes[chave(n)] = " ".join(str(n).split())
    hoje_k: Counter = Counter()
    for n, q in hoje.items():
        hoje_k[chave(n)] += q
        mes[chave(n)] += q
        nomes[chave(n)] = " ".join(n.split())
    frentes_mes = Counter(_frentes_mes_ate_ontem(bq, dia, colab_frentes))
    frentes_mes.update(frentes_hoje)
    return {"dia": dia, "hoje": dict(hoje_k), "mes": dict(mes), "nomes": nomes, "colab_frentes": chave(colab_frentes),
            "frentes_hoje": dict(frentes_hoje), "frentes_mes": dict(frentes_mes), "editados_fora": len(antigos),
            "base_ate": _base_desatualizada(bq, dia)}


def _frentes_txt(frentes: dict[str, int], total: int) -> str:
    if not frentes:
        return ""
    itens = sorted(frentes.items(), key=lambda kv: (kv[0] != "Perdidos", -kv[1], kv[0]))
    partes = [f"{f} {n}" for f, n in itens]
    resto = total - sum(frentes.values())
    if resto > 0:
        partes.append(f"outras {resto}")
    return " (" + " · ".join(partes) + ")"


def montar(r: dict, agora: datetime) -> str:
    dia: date = r["dia"]
    local = agora.astimezone(FUSO)
    fechamento = local.date() != dia
    ap = apelidos(list(r["nomes"].values()))
    nome = lambda k: ap[r["nomes"][k]]   # noqa: E731
    cab = (f"📊 *Consultas marcadas* · fechamento de {dia.strftime('%d/%m')}" if fechamento
           else f"📊 *Consultas marcadas* · {dia.strftime('%d/%m')}, {local.strftime('%Hh%M').replace('h00', 'h')}")
    out = [cab, "", "*Ontem*" if fechamento else "*Hoje*"]
    if r["hoje"]:
        for k, n in sorted(r["hoje"].items(), key=lambda kv: (-kv[1], nome(kv[0]))):
            extra = _frentes_txt(r["frentes_hoje"], n) if k.startswith(r["colab_frentes"]) else ""
            out.append(f"{nome(k)}: {n}{extra}")
        out.append(f"Total: {sum(r['hoje'].values())}")
    else:
        out.append("Nenhuma consulta marcada até agora.")
    out += ["", f"*{MESES[dia.month - 1].capitalize()} (acumulado)*"]
    for k, n in sorted(r["mes"].items(), key=lambda kv: (-kv[1], nome(kv[0]))):
        extra = _frentes_txt(r["frentes_mes"], n) if k.startswith(r["colab_frentes"]) else ""
        out.append(f"{nome(k)}: {n}{extra}")
    out.append(f"Total: {sum(r['mes'].values())}")
    if r.get("base_ate"):
        out += ["", f"⚠️ Base do Power BI sem atualizar desde {r['base_ate'].strftime('%d/%m')}: o acumulado pode estar incompleto."]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------- job
def rodar(dry_run: bool = False, agora: datetime | None = None) -> dict:
    c = _cfg()
    if not c.get("ativo", False):
        return {"ignorado": "relatorio_agendamentos.ativo = false"}
    from google.cloud import bigquery
    from celeste.ferramentas import meta, tisaude
    agora = agora or datetime.now(timezone.utc)
    r = calcular(dia_do_relatorio(agora), tisaude.TiSaude(), bigquery.Client(project=config.PROJETO_GCP), c)
    texto = montar(r, agora)
    resumo = {"dia": r["dia"].isoformat(), "hoje": sum(r["hoje"].values()), "mes": sum(r["mes"].values()), "texto": texto,
              "enviados": 0, "erros": [], "dry_run": dry_run}
    if dry_run:
        return resumo
    mt = meta.Meta()
    for numero in c.get("destinatarios") or []:
        try:
            mt.enviar_texto(str(numero), texto)
            resumo["enviados"] += 1
        except Exception as e:   # noqa: BLE001  — janela de 24 h fechada é o caso comum: o destinatário precisa escrever para o número
            log.warning("relatório de agendamentos não enviado para o final %s: %s", str(numero)[-4:], str(e)[:300])
            resumo["erros"].append({"final": str(numero)[-4:], "erro": str(e)[:300]})
    log.info("relatório de agendamentos: dia %s, hoje %d, mês %d, enviados %d, erros %d", resumo["dia"], resumo["hoje"], resumo["mes"],
             resumo["enviados"], len(resumo["erros"]))
    return resumo
