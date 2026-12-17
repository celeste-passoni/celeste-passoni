# -*- coding: utf-8 -*-
"""Relatório de agendamentos de CONSULTA por "marcado por" (11/12/2026, pedido da Tecnologia).

De hora em hora (10h às 00h) a Celeste manda, pelo número antigo, para os celulares de `relatorio_agendamentos.destinatarios`:
  • as consultas marcadas NO DIA, por quem marcou;
  • o acumulado do MÊS, por quem marcou;
  • as da Maria Fernanda abertas por frente (Perdidos, Canceladas, Orçamento…).

De onde vem cada número:
  • BASE: `gold.atendimentos` (a mesma do Power BI), procedimentos de consulta (Dra. Luciana e equipe médica), sem paciente de teste.
  • AO VIVO: o que o TI Saúde mostra (`GET /agenda`, todas as agendas, do dia 1º em diante) e a base ainda NÃO conhece, ou seja,
    marcado depois da última carga dela.
  • DIA ORIGINAL: o TI Saúde troca a data de marcação quando o agendamento é editado (remarcação, confirmação). Como os ids seguem a
    ordem de criação, a data original sai da comparação com os agendamentos de id maior (`datas_originais`). Por isso o número de
    um dia pode ser menor que o do Power BI, que conta a remarcação no dia em que ela foi feita.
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
def _agenda_ao_vivo(ts, dia: date, dias_a_frente: int) -> list[dict]:
    """Tudo o que o TI Saúde tem na agenda do dia 1º em diante (todas as agendas, todos os procedimentos), lido na hora.
    Quem foi marcado neste mês só pode ter data de atendimento do dia 1º em diante."""
    ag = ts._req("GET", "/agenda", params={"dataInicio": dia.replace(day=1).isoformat(), "dataFim": (dia + timedelta(days=dias_a_frente)).isoformat()}) or []
    return [a for a in ag if not a.get("deletado") and a.get("marcacao")]


def _base(bq, dia: date) -> list[dict]:
    """A base do Power BI (gold.atendimentos) desde 45 dias antes do mês: todos os agendamentos (id e dia de marcação servem para
    achar a data original, ver `datas_originais`) e, nos de consulta, quem marcou e o celular. Paciente de teste sai."""
    q = f"""SELECT id, DATE(marcacao) d, marcadopor, RIGHT(REGEXP_REPLACE(COALESCE(celular_sem_ddd, ''), r'[^0-9]', ''), 8) f,
              tipo_procedimento IN UNNEST(@procs) AND marcadopor IS NOT NULL
                AND NOT REGEXP_CONTAINS(UPPER(COALESCE(nome, '')), r'\\bTESTE\\b')
                AND TRIM(COALESCE(nome, '')) <> '' consulta   -- 14/12/2026: paciente excluído do TI Saúde chega sem nome (testes do cadastro 6800 voltaram a contar)
            FROM `{PROJETO}.gold.atendimentos`
            WHERE DATE(marcacao) >= DATE '{(dia.replace(day=1) - timedelta(days=45)).isoformat()}' AND id IS NOT NULL"""
    from google.cloud import bigquery
    job = bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("procs", "STRING", list(PROCEDIMENTOS_GOLD))]))
    return [{"id": int(r.id), "dia": r.d, "marcadopor": r.marcadopor, "final8": r.f, "consulta": bool(r.consulta)} for r in job.result()]


def datas_originais(marcacoes: dict[int, date]) -> dict[int, date]:
    """O TI Saúde troca a data de marcação quando o agendamento é editado (remarcação, confirmação, cancelamento). Os ids são dados em
    ordem de criação, então um agendamento não pode ter sido criado DEPOIS de outro com id maior: a data original é, no máximo, a
    menor data de marcação entre ele e todos os de id maior. Ex. (11/12/2026): 47190481 aparece como marcado em 11/12 (a lead só
    antecipou a consulta), mas o 47190493, criado depois, é de 10/12 → o 47190481 é de 10/12."""
    out: dict[int, date] = {}
    menor: date | None = None
    for i in sorted(marcacoes, reverse=True):
        menor = marcacoes[i] if menor is None or marcacoes[i] < menor else menor
        out[i] = menor
    return out


def _periodos_por_contato(bq, finais8: list[str], dia: date) -> dict[str, list[dict]]:
    """Períodos (frente, 1ª e última execução no mês) de cada contato nas listas de resgate, pelos 8 últimos dígitos do celular."""
    finais8 = sorted({f for f in finais8 if len(f) == 8})
    if not finais8:
        return {}
    q = f"""SELECT RIGHT(REGEXP_REPLACE(contato, r'[^0-9]', ''), 8) f, frente, MIN(data_execucao) ini, MAX(data_execucao) fim
            FROM `{PROJETO}.automacoes.resgate_leads_diario`
            WHERE data_execucao >= DATE '{(dia.replace(day=1) - timedelta(days=62)).isoformat()}' AND data_execucao <= DATE '{dia.isoformat()}'
              AND RIGHT(REGEXP_REPLACE(contato, r'[^0-9]', ''), 8) IN UNNEST(@finais)
            GROUP BY 1, 2, DATE_TRUNC(data_execucao, MONTH)"""
    from google.cloud import bigquery
    job = bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("finais", "STRING", finais8)]))
    out: dict[str, list[dict]] = {}
    for r in job.result():
        out.setdefault(r.f, []).append({"frente": r.frente, "ini": r.ini, "fim": r.fim})
    return out


def _chegada_dos_leads(bq, linhas: list[dict], inicio: date) -> dict[int, date]:
    """Dia em que o lead de cada agendamento da Celeste foi criado, por id do agendamento.
    14/12/2026 (clínica): lead novo = marcou no mesmo dia em que foi criado; o resto é resgate.
    O número que vale é o WhatsApp da conversa da Celeste que fez o agendamento (o celular do cadastro pode ser outro); sem conversa,
    o celular do cadastro. A data vem da gold.leads (a base do Power BI); lead de hoje que a base ainda não trouxe vem do registro da
    Celeste (conversa `lead_novo`, hora em que ele chegou pelo número oficial)."""
    numero = {int(l["id"]): l.get("final8") or "" for l in linhas}
    chegou: dict[str, date] = {}
    try:
        from google.cloud import firestore
        db = firestore.Client(project=config.PROJETO_GCP)
        desde = datetime(inicio.year, inicio.month, inicio.day, tzinfo=FUSO)
        for d in db.collection("conversas").where(filter=firestore.FieldFilter("agendado_em", ">=", desde)).stream():
            c = d.to_dict() or {}
            f = re.sub(r"\D", "", str(c.get("contato") or ""))[-8:]
            ids = {c.get("id_agendamento_tisaude")} | {x.get("id_agendamento") for x in (c.get("consultas_adicionais") or []) if isinstance(x, dict)}
            for i in ids:
                if i and int(i) in numero and len(f) == 8:
                    numero[int(i)] = f
            em = c.get("lead_novo_em")
            if c.get("lead_novo") and isinstance(em, datetime) and len(f) == 8:
                chegou[f] = min(chegou.get(f, date.max), em.astimezone(FUSO).date())
    except Exception as e:   # noqa: BLE001
        log.warning("relatório: não li as conversas da Celeste: %s", str(e)[:200])
    finais8 = sorted({f for f in numero.values() if len(f) == 8})
    if finais8:
        q = f"""SELECT RIGHT(REGEXP_REPLACE(COALESCE(celular_sem_ddd, ''), r'[^0-9]', ''), 8) f, MIN(DATE(created_at, 'America/Sao_Paulo')) d
                FROM `{PROJETO}.gold.leads` WHERE RIGHT(REGEXP_REPLACE(COALESCE(celular_sem_ddd, ''), r'[^0-9]', ''), 8) IN UNNEST(@finais) GROUP BY 1"""
        from google.cloud import bigquery
        job = bq.query(q, job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("finais", "STRING", finais8)]))
        for r in job.result():
            chegou[r.f] = min(chegou.get(r.f, date.max), r.d)   # a base manda: é a 1ª vez que o número apareceu
    return {i: chegou[f] for i, f in numero.items() if f in chegou}


def origem_da_celeste(linhas: list[dict], chegada: dict[int, date], dia: date) -> tuple[dict[str, int], dict[str, int]]:
    """(hoje, mês) das consultas da Celeste em 'Lead novo' (criado no dia da marcação) e 'Resgate' (o resto)."""
    hoje: Counter = Counter()
    mes: Counter = Counter()
    for l in linhas:
        o = "Lead novo" if chegada.get(int(l["id"])) == l["dia"] else "Resgate"
        mes[o] += 1
        if l["dia"] == dia:
            hoje[o] += 1
    return dict(hoje), dict(mes)


# ---------------------------------------------------------------------------------------------------------------- cálculo
def sem_remarcacao_no_dia(linhas: list[dict]) -> list[dict]:
    """17/12/2026 (pedido do usuário): o mesmo paciente (mesmo celular) que desmarca e marca de novo no MESMO dia conta 1 consulta só,
    a ÚLTIMA (maior id), que é a que vale (médico certo). Caso de 16/12: lead novo marcou com a Dra. às 23h15 e 7 min depois trocou para o Dr. Lucas (id novo).
    Sem celular não dá para saber se é a mesma pessoa: conta normal."""
    vistos: set = set()
    out = []
    for l in sorted(linhas, key=lambda x: -int(x["id"])):
        k = (l["dia"], l.get("final8") or f"sem-celular-{l['id']}")
        if k in vistos:
            continue
        vistos.add(k)
        out.append(l)
    return sorted(out, key=lambda x: int(x["id"]))


def calcular(dia: date, ts, bq, c: dict | None = None) -> dict:
    """Consultas do mês = as da base do Power BI + as que o TI Saúde mostra e a base ainda não conhece (marcadas depois da última
    carga), cada uma no seu dia ORIGINAL de marcação (`datas_originais`).
    12/12/2026: a 1ª versão somava "a base até ontem + hoje"; a base tinha parado às 21h e a consulta marcada às 23h48 sumiu."""
    c = c or _cfg()
    colab_frentes = c.get("abrir_por_frente", "Maria Fernanda")
    inicio = dia.replace(day=1)
    base = _base(bq, dia)
    ao_vivo = _agenda_ao_vivo(ts, dia, int(c.get("dias_a_frente", 240)))
    marcacoes = {b["id"]: b["dia"] for b in base}
    na_base = set(marcacoes)
    for a in ao_vivo:
        d = date.fromisoformat(str(a["marcacao"])[:10])
        i = int(a["id"])
        marcacoes[i] = min(marcacoes[i], d) if i in marcacoes else d   # a base guarda a data mais antiga que já viu
    original = datas_originais(marcacoes)
    linhas = [{**b, "dia": original[b["id"]]} for b in base if b["consulta"] and inicio <= original[b["id"]] <= dia]
    fora_da_base = 0
    for a in ao_vivo:
        i = int(a["id"])
        if i in na_base or a.get("idProcedimento") not in PROCEDIMENTOS_API or not (inicio <= original[i] <= dia):
            continue
        try:
            pac = ts.dados_paciente(int(a["idPcte"])) or {}
        except Exception as e:   # noqa: BLE001
            log.warning("relatório: não li o paciente %s: %s", a.get("idPcte"), e)
            pac = {}
        if _TESTE.search(str(pac.get("nome") or "")):
            continue
        fora_da_base += 1
        linhas.append({"id": i, "dia": original[i], "marcadopor": str(a.get("marcadopor") or "Sem nome"),
                       "final8": re.sub(r"\D", "", str(pac.get("celular") or ""))[-8:]})
    linhas = sem_remarcacao_no_dia(linhas)
    hoje: Counter = Counter()
    mes: Counter = Counter()
    nomes: dict[str, str] = {}
    for l in linhas:
        k = chave(l["marcadopor"])
        nomes.setdefault(k, " ".join(str(l["marcadopor"]).split()))
        mes[k] += 1
        if l["dia"] == dia:
            hoje[k] += 1
    da_colab = [l for l in linhas if chave(l["marcadopor"]).startswith(chave(colab_frentes))]
    periodos = _periodos_por_contato(bq, [l["final8"] for l in da_colab], dia)
    frentes_hoje: Counter = Counter()
    frentes_mes: Counter = Counter()
    for l in da_colab:
        f = frente_vigente(periodos.get(l["final8"], []), l["dia"])
        frentes_mes[f] += 1
        if l["dia"] == dia:
            frentes_hoje[f] += 1
    da_celeste = [l for l in linhas if chave(l["marcadopor"]).startswith("celeste")]
    chegada: dict[int, date] = {}
    try:
        chegada = _chegada_dos_leads(bq, da_celeste, inicio)
        origem_hoje, origem_mes = origem_da_celeste(da_celeste, chegada, dia)
    except Exception as e:   # noqa: BLE001  — sem a divisão o relatório sai como antes
        log.warning("relatório: divisão lead novo × resgate indisponível: %s", str(e)[:200])
        origem_hoje, origem_mes = {}, {}
    proc_vivo = {int(a["id"]): a.get("idProcedimento") for a in ao_vivo}
    celeste = [{"id": int(l["id"]), "dia": l["dia"], "lead_novo": chegada.get(int(l["id"])) == l["dia"], "proc": proc_vivo.get(int(l["id"]))}
               for l in da_celeste]   # 17/12/2026: detalhe para o fechamento diário da Celeste (médico e origem)
    return {"dia": dia, "hoje": dict(hoje), "mes": dict(mes), "nomes": nomes, "colab_frentes": chave(colab_frentes),
            "frentes_hoje": dict(frentes_hoje), "frentes_mes": dict(frentes_mes), "fora_da_base": fora_da_base,
            "origem_hoje": origem_hoje, "origem_mes": origem_mes, "celeste": celeste}


def _frentes_txt(frentes: dict[str, int], total: int) -> str:
    if not frentes:
        return ""
    itens = sorted(frentes.items(), key=lambda kv: (kv[0] != "Perdidos", -kv[1], kv[0]))
    partes = [f"{f} {n}" for f, n in itens]
    resto = total - sum(frentes.values())
    if resto > 0:
        partes.append(f"outras {resto}")
    return " (" + " · ".join(partes) + ")"


def _origem_txt(origem: dict[str, int]) -> str:
    partes = [f"{o} {origem[o]}" for o in ("Lead novo", "Resgate") if origem.get(o)]
    return " (" + " · ".join(partes) + ")" if partes else ""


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
            extra = _origem_txt(r.get("origem_hoje") or {}) if k.startswith("celeste") else extra
            out.append(f"{nome(k)}: {n}{extra}")
        out.append(f"Total: {sum(r['hoje'].values())}")
    else:
        out.append("Nenhuma consulta marcada até agora.")
    out += ["", f"*{MESES[dia.month - 1].capitalize()} (acumulado)*"]
    for k, n in sorted(r["mes"].items(), key=lambda kv: (-kv[1], nome(kv[0]))):
        extra = _frentes_txt(r["frentes_mes"], n) if k.startswith(r["colab_frentes"]) else ""
        extra = _origem_txt(r.get("origem_mes") or {}) if k.startswith("celeste") else extra
        out.append(f"{nome(k)}: {n}{extra}")
    out.append(f"Total: {sum(r['mes'].values())}")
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
