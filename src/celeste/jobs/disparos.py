# -*- coding: utf-8 -*-
"""Disparo de templates para Leads Perdidos, seguindo os ciclos de `disparos.passos` no YAML.

Quem responde a um template sai da esteira (o orquestrador assume e muda o status da conversa).
Quem respondeu e parou (objeção, 'vou pensar') volta pela tabela `template_por_status`
após os dias de `leads_perdidos.recontato_por_status_ia`.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from google.cloud import firestore

from celeste.comum import config, lead_novo, nomes
from celeste.ferramentas import canal, meta, tisaude
from celeste.jobs import passagem, templates_texto

log = logging.getLogger(__name__)
FUSO = ZoneInfo(config.FUSO)


@dataclass
class Decisao:
    template: Optional[str]  # T1..T4; None = encerrar a esteira para este lead (sem envio)
    motivo: str              # 'passo 2 do ciclo 1' | 'recontato após Achou caro' | 'esteira encerrada'
    novo_passo: int
    novo_ciclo: int = 1      # nº do ciclo em que este envio acontece


def _inicio_min(h) -> int:
    """Início de uma rodada em minutos do dia: 11 → 660; "19:30" → 1170 (10/12/2026: rodada da noite às 19h30)."""
    hh, _, mm = str(h).partition(":")
    return int(hh) * 60 + int(mm or 0)


def rodada_atual(agora: Optional[datetime] = None, d: Optional[dict] = None) -> Optional[int]:
    """07/12/2026 (clínica): a esteira roda em RODADAS (`disparos.rodadas`, ex.: [11, "19:30"]), cada uma com `rodada_duracao_horas`
    (aceita fração, ex.: 2.5) para dar conta do volume e das novas tentativas de quem estava em conversa ao vivo. Devolve a HORA
    da rodada em curso (19 para "19:30"), ou None."""
    d = d or config.parametros()["disparos"]
    agora = agora or datetime.now(FUSO)
    padrao = max(1.0, float(d.get("rodada_duracao_horas") or 1))
    por_rodada = {str(k): float(v) for k, v in (d.get("rodada_duracao_por_inicio") or {}).items()}   # 16/12/2026: manhã mais longa
    agora_min = agora.hour * 60 + agora.minute
    return next((_inicio_min(h) // 60 for h in (d.get("rodadas") or [])
                 if _inicio_min(h) <= agora_min < _inicio_min(h) + por_rodada.get(str(h), padrao) * 60), None)


def dentro_do_horario(agora: Optional[datetime] = None, d: Optional[dict] = None) -> bool:
    d = d or config.parametros()["disparos"]
    h = d["horario"]
    agora = agora or datetime.now(FUSO)
    if h.get("dias_uteis") and agora.weekday() >= 5:
        return False
    if d.get("rodadas"):
        return rodada_atual(agora, d) is not None
    return int(h["inicio"]) <= agora.hour < int(h["fim"])


def finais_da_rodada(agora: Optional[datetime] = None, d: Optional[dict] = None) -> Optional[set]:
    """Divisão do ESTOQUE no primeiro dia (07/12/2026): `disparos.divisao_por_final` = {data: {hora da rodada: [finais]}}.
    Nas datas listadas, cada rodada só envia para os celulares daqueles finais; nos outros dias devolve None (sem divisão)."""
    d = d or config.parametros()["disparos"]
    agora = agora or datetime.now(FUSO)
    do_dia = (d.get("divisao_por_final") or {}).get(agora.strftime("%Y-%m-%d"))
    rodada = rodada_atual(agora, d)
    if not do_dia or rodada is None:
        return None
    finais = do_dia.get(rodada, do_dia.get(str(rodada)))
    return {int(x) for x in finais} if finais is not None else None


def limite_do_dia(d: dict, agora: Optional[datetime] = None) -> int:
    """Teto de envios do dia NESTA rodada. 08/12/2026 (clínica): metade do estoque hoje, dividida entre a rodada das 11h e a das
    20h. `disparos.limite_acumulado_por_rodada` = {data: {hora da rodada: teto acumulado do dia}}; a rodada para quando o total do
    dia chega ao teto dela. Sem a data (ou fora de rodada) vale só o `limite_diario`."""
    agora = agora or datetime.now(FUSO)
    teto = int(d["limite_diario"])
    do_dia = (d.get("limite_acumulado_por_rodada") or {}).get(agora.strftime("%Y-%m-%d")) or {}
    rodada = rodada_atual(agora, d)
    da_rodada = do_dia.get(rodada, do_dia.get(str(rodada))) if rodada is not None else None
    return min(teto, int(da_rodada)) if da_rodada is not None else teto


def recem_perdido(lead: dict, agora: Optional[datetime] = None, d: Optional[dict] = None) -> bool:
    """08/12/2026 (clínica): o lead completou as 24 h de ontem (0h) para cá? Com `disparos.recem_perdidos_primeiro_dias` = 1,
    quem virou perdido ontem ou hoje vai na frente do estoque e não entra na divisão por final. Sem o parâmetro: ninguém."""
    d = d or config.parametros()["disparos"]
    dias = d.get("recem_perdidos_primeiro_dias")
    criado = lead.get("lead_created_at")
    if dias is None or not criado:
        return False
    agora = (agora or datetime.now(FUSO)).astimezone(FUSO)
    inicio = agora.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=int(dias))
    return _dt(criado) + timedelta(hours=24) >= inicio


def ordenar_fila(docs: list, d: Optional[dict] = None, agora: Optional[datetime] = None) -> list:
    """Prioridade da fila (07/12/2026, clínica): com `disparos.nunca_abordados_primeiro`, vêm antes os leads que a Celeste nunca
    abordou (passo 0) e depois os que já receberam template dela. É só prioridade: os já abordados também entram, quando chega a
    vez. Dentro de cada grupo vale a ordem da consulta (`disparos.priorizar`: mais antigos ou mais recentes pela criação do lead).
    08/12/2026: antes de todos vêm os que viraram perdidos de ontem para cá (`recem_perdido`)."""
    d = d or config.parametros()["disparos"]

    def chave(doc) -> tuple:
        lead = doc.to_dict() or {}
        return (not recem_perdido(lead, agora, d),
                bool(d.get("nunca_abordados_primeiro")) and int(lead.get("passo") or 0) > 0)

    return sorted(docs, key=chave)   # ordenação estável


def no_estoque(lead: dict, agora: Optional[datetime] = None, d: Optional[dict] = None) -> bool:
    """O lead já tinha completado 24 h quando a primeira rodada do dia começou? Só esses (o estoque) entram na divisão por final;
    quem completa as 24 h ao longo do dia vai na rodada seguinte, qualquer que seja o final do celular."""
    d = d or config.parametros()["disparos"]
    agora = (agora or datetime.now(FUSO)).astimezone(FUSO)
    rodadas = [_inicio_min(h) for h in (d.get("rodadas") or [])]
    criado = lead.get("lead_created_at")
    if not rodadas or not criado:
        return True
    primeira = agora.replace(hour=min(rodadas) // 60, minute=min(rodadas) % 60, second=0, microsecond=0)
    return _dt(criado) + timedelta(hours=24) <= primeira


def decidir(lead: dict, agora: datetime, tarde_livre_hoje: Optional[bool] = None, d: Optional[dict] = None) -> Optional[Decisao]:
    """Qual template este lead recebe agora? None = nada hoje. `d` = `disparos` já com o que o painel sobrescreve."""
    p = config.parametros()
    d = d or p["disparos"]
    if not lead.get("elegivel") or lead.get("opt_out"):
        return None
    status = lead.get("status_ia") or "Não contatado"
    ultimo_lead = lead.get("ultima_msg_lead_em")
    ultimo_tpl = lead.get("ultimo_template_em")

    # 1) recontato de quem respondeu e parou
    if status == "Vamos retornar na data solicitada":
        return None   # 27/10/2026: hora exata pedida pelo lead é do job de retornos (celeste-retornos, a cada minuto), não da esteira
    if status in d["template_por_status"]:
        # 13/11/2026: recontato por status só UMA vez por lead. O T2r também tem o botão "Agora não": quem tocava de novo voltava
        # para "Agora não" e recebia outro T2r no dia seguinte, em laço (um lead recebeu 2 seguidos e respondeu "De novo").
        # 18/11/2026 (clínica): o limite passou a ser por LEAD, não por status. Um lead recebeu o recontato de "Irá nos retornar",
        # tocou "Agora não" e, com o status trocado, recebeu o mesmo T2r de novo no dia seguinte.
        if any(str(t.get("motivo") or "").startswith("recontato após") for t in (lead.get("templates_enviados") or [])):
            return None
        dias = p["leads_perdidos"]["recontato_por_status_ia"].get(status)
        quando = lead.get("proximo_recontato_em")
        if dias == "na data":
            if not quando:
                return None
        elif dias is None:
            return None
        else:
            base = ultimo_lead or ultimo_tpl
            if not base:
                return None
            quando = base + timedelta(days=int(dias))
        if _dt(quando) <= agora and _dt(ultimo_tpl) < agora - timedelta(hours=20):
            return Decisao(d["template_por_status"][status], f"recontato após '{status}'", int(lead.get("passo") or 0))
        return None

    # 2) esteira de templates (só quem nunca respondeu)
    if status not in ("Não contatado", "Template enviado (1°)", "Template enviado (2°)", "Template enviado (3°)"):
        return None
    passos = d["passos"]
    passo = int(lead.get("passo") or 0)
    ciclo = int(lead.get("ciclos") or 1)
    # 29/10/2026 (decisão da clínica): qualquer resposta (normal, automática, "não quero") tira da esteira, mesmo com o status
    # ainda em "Template enviado"; falha de entrega definitiva do último template também (`respondeu_em`/`falha_entrega`: rodar)
    if passo > 0 and (ultimo_lead or lead.get("respondeu_em")):
        return None
    if lead.get("falha_entrega") in set(d.get("falhas_que_param_esteira") or []):
        return None
    pausa = d.get("pausa_por_falha") or {}   # 16/12/2026 (clínica): 3 falhas seguidas "a Meta optou por não enviar" = 30 dias sem template
    if (pausa and lead.get("falha_entrega") == int(pausa.get("codigo") or 0) and int(lead.get("falhas_seguidas") or 0) >= int(pausa.get("seguidas") or 3)
            and ultimo_tpl and _dt(ultimo_tpl) + timedelta(days=int(pausa.get("dias") or 30)) > agora):
        return None
    # 07/12/2026 (clínica): o número oficial (MarketZap) passou a ser o da Celeste. Quem estava no meio da esteira no número
    # antigo e nunca respondeu recomeça pelo primeiro contato no canal novo, com um intervalo mínimo desde o último template.
    canal_atual = d.get("canal") or "meta"
    if passo > 0 and (lead.get("canal_esteira") or "meta") != canal_atual:
        if ultimo_tpl and _dt(ultimo_tpl) + timedelta(days=int(d.get("pausa_troca_canal_dias", 1))) > agora:
            return None
        return Decisao(passos[0]["template"], f"passo 1 (ciclo {ciclo + 1}, primeiro contato no canal {canal_atual})", 1, ciclo + 1)
    if passo >= len(passos):
        # fim da esteira: pausa e recomeça. 24/11/2026 (decisão da clínica): quem não respondeu continua recebendo, ciclo após
        # ciclo; só o opt-out tira da esteira. `max_ciclos: 0` = sem limite (antes eram 2 ciclos e "Sem resposta (esteira encerrada)")
        if ultimo_tpl and _dt(ultimo_tpl) + timedelta(days=int(d["pausa_apos_ultimo_passo_dias"])) > agora:
            return None
        max_ciclos = int(d.get("max_ciclos") or 0)
        if max_ciclos and ciclo >= max_ciclos:
            return Decisao(None, "esteira encerrada (sem resposta após os ciclos previstos)", passo, ciclo)
        passo = int(d["reiniciar_no_passo"]); ciclo += 1
    prox = passos[passo]
    if passo > 0 or ultimo_tpl:
        if not ultimo_tpl or _dt(ultimo_tpl) + timedelta(days=int(prox["apos_dias"])) > agora:
            return None
    if prox.get("so_se_horario_livre_hoje_a_tarde") and not tarde_livre_hoje:
        return None
    return Decisao(prox["template"], f"passo {passo + 1} (ciclo {ciclo})", passo + 1, ciclo)


def _dt(v) -> datetime:
    if v is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, date):                       # data sem hora = "a partir do início daquele dia" (hora local)
        return datetime(v.year, v.month, v.day, 0, tzinfo=FUSO)
    s = str(v)
    if "T" in s or " " in s:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=FUSO)   # 27/10/2026: "2026-10-27T11:30" gravado pela Celeste é hora de São Paulo
    return datetime.fromisoformat(s).replace(tzinfo=FUSO)


def _dt_retorno(v) -> datetime:
    """Hora do retorno combinado. Só data ("me chama na terça") = às `disparos.retorno_hora_padrao` (10h) daquele dia, hora local;
    antes (até 02/11/2026) caía à meia-noite. Data com hora segue como está."""
    dt = _dt(v)
    so_data = isinstance(v, date) and not isinstance(v, datetime) or (isinstance(v, str) and "T" not in v and " " not in v)
    if so_data:
        hora = int(config.parametros()["disparos"].get("retorno_hora_padrao", 10))
        dt = dt.replace(hour=hora, minute=0)
    return dt


def numeros_teste(db) -> set:
    """Números internos de teste (lista do painel, config/atendimento)."""
    cfg = db.collection("config").document("atendimento").get().to_dict() or {}
    return {str(n) for n in (cfg.get("numeros_teste") or [])}


def e_teste(doc: dict, numeros: set) -> bool:
    """27/10/2026 (decisão da clínica): números de teste não participam de nenhuma fila nem esteira, não recebem nenhum disparo.
    Vale para lead (`celular`) e conversa (`contato`), marcados como teste ou com número da lista do painel."""
    return bool(doc.get("teste")) or str(doc.get("celular") or doc.get("contato") or "") in numeros


def _completar_resposta_e_entrega(db, lead: dict) -> None:
    """Lead já abordado e ainda na esteira: traz da conversa se ele escreveu algo (o gateway grava `primeira_msg_lead_em` em
    qualquer mensagem, inclusive resposta automática) e o código de erro da entrega do último template (`status_entrega`)."""
    if int(lead.get("passo") or 0) <= 0 or lead.get("status_ia") not in ("Template enviado (1°)", "Template enviado (2°)", "Template enviado (3°)"):
        return
    if lead.get("conversa_id"):
        conv = db.collection("conversas").document(lead["conversa_id"]).get().to_dict() or {}
        lead["respondeu_em"] = conv.get("primeira_msg_lead_em") or conv.get("ultima_msg_lead_em")
    from celeste.jobs.status_mktzap import codigo_do_erro

    def _codigo(wamid):
        st = db.collection("status_entrega").document(wamid).get().to_dict() or {} if wamid else {}
        if st.get("status") != "failed":
            return None
        e = next((x for x in (st.get("erros") or []) if isinstance(x, dict)), {})
        return e.get("code") or codigo_do_erro(e.get("title"))   # 16/12/2026: status do MarketZap vem só com o texto
    enviados = [t or {} for t in (lead.get("templates_enviados") or [])]
    if enviados and enviados[-1].get("wamid"):
        lead["falha_entrega"] = _codigo(enviados[-1]["wamid"])
        # 16/12/2026 (clínica): falhas SEGUIDAS do mesmo código temporário (131049, "a Meta optou por não enviar") pausam o lead
        pausa = config.parametros()["disparos"].get("pausa_por_falha") or {}
        if pausa and lead["falha_entrega"] == int(pausa.get("codigo") or 0):
            seguidas = 1
            for t in reversed(enviados[:-1][-(int(pausa.get("seguidas") or 3) - 1):]):
                if _codigo(t.get("wamid")) != lead["falha_entrega"]:
                    break
                seguidas += 1
            lead["falhas_seguidas"] = seguidas


TRAVA_MINUTOS = 35   # uma rodada de 100 envios leva ~17 min; a trava expira sozinha se o processo morrer


def trava_livre(doc: Optional[dict], agora: datetime) -> bool:
    """A trava está livre se não existe ou se já expirou."""
    ate = (doc or {}).get("ate")
    return not ate or _dt(ate) <= agora


def _travar(db, agora: datetime) -> bool:
    """08/11/2026: o Cloud Scheduler disparou a rodada das 9h duas vezes (9h00 e 9h01) e, com 3 instâncias no jobs, as duas
    rodaram em paralelo: 191 envios num dia de limite 100. Só uma rodada por vez (transação no Firestore)."""
    ref = db.collection("config").document("disparos_trava")

    @firestore.transactional
    def _tentar(tx):
        atual = ref.get(transaction=tx).to_dict()
        if not trava_livre(atual, agora):
            return False
        tx.set(ref, {"ate": agora + timedelta(minutes=TRAVA_MINUTOS), "desde": agora})
        return True

    return bool(_tentar(db.transaction()))


def _destravar(db) -> None:
    db.collection("config").document("disparos_trava").set({"ate": None, "liberada_em": datetime.now(timezone.utc)}, merge=True)


def ja_recebeu_depois(fresco: Optional[dict], retrato: dict) -> bool:
    """O lead recebeu algum template depois do retrato tirado no início da rodada? (53 leads receberam o T1 em dobro em 08/11/2026)"""
    a, b = (fresco or {}).get("ultimo_template_em"), retrato.get("ultimo_template_em")
    if not a:
        return False
    return not b or _dt(a) > _dt(b)


def _enviados_hoje(db) -> int:
    hoje = datetime.now(FUSO).strftime("%Y-%m-%d")
    doc = db.collection("disparos_diarios").document(hoje).get().to_dict() or {}
    return int(doc.get("enviados", 0))


_TARDE: dict = {}


def _tarde_livre_hoje(ts: tisaude.TiSaude) -> bool:
    """Confere se há horário livre hoje à tarde; guarda o primeiro (hora + profissional) para o T5."""
    _TARDE.clear()
    try:
        hoje = date.today()
        for prof in ("dr_lucas", "dra_luciana"):
            for h in ts.buscar_horarios(prof, dias=1, a_partir_de=hoje):
                if h["data"] == hoje.isoformat() and int(h["hora"][:2]) >= 12:
                    _TARDE.update({"horario": h["hora"][:5].replace(":00", "h").replace(":", "h"),
                                   "profissional": config.profissional(prof)["profissional"]})
                    return True
    except Exception as e:
        log.warning("não conferiu tarde livre: %s", e)
    return False


def _extras_template(codigo: str, tarde: bool, lead: Optional[dict] = None) -> dict:
    if codigo == "T4":
        return {"mes": templates_texto.MESES[datetime.now(FUSO).month - 1]}
    if codigo == "T5":
        return dict(_TARDE)
    return {}


def templates_aprovados(mt) -> Optional[set]:
    """Nomes dos templates APPROVED na Meta; None se a consulta falhar (aí ninguém é bloqueado por isso)."""
    try:
        return {t["name"] for t in mt.templates() if str(t.get("status", "")).upper() == "APPROVED"}
    except Exception as e:  # noqa: BLE001
        log.warning("não consegui listar os templates na Meta (%s); seguindo sem a checagem", e)
        return None


def escolher_template(codigo: str, d: dict, aprovados: Optional[set]) -> Optional[str]:
    """Nome do template a enviar: o principal se aprovado (ou sem checagem), senão a reserva de `templates_reserva`; None se nenhum serve."""
    principal = d["templates"][codigo]
    if aprovados is None or principal in aprovados:
        return principal
    reserva = (d.get("templates_reserva") or {}).get(codigo)
    if reserva and reserva in aprovados:
        log.warning("template %s (%s) não está aprovado na Meta; usando a reserva %s", codigo, principal, reserva)
        return reserva
    log.warning("template %s (%s) não está aprovado na Meta e não há reserva aprovada; lead pulado", codigo, principal)
    return None


def rodar(dry_run: bool = False, forcar_horario: bool = False, limite: Optional[int] = None,
          apenas: Optional[set] = None, sem_limite_diario: bool = False) -> dict:
    """apenas = só estes códigos (ex.: {"T1"}); sem_limite_diario = cota é só `limite` (uso manual pela CLI, 10/11/2026: T1 para todos os que esperavam)."""
    p = config.parametros()
    d = dict(p["disparos"])
    db = firestore.Client(project=config.PROJETO_GCP)
    d.update(db.collection("config").document("disparos").get().to_dict() or {})   # o painel sobrescreve ativo/limites
    resumo = {"dry_run": dry_run, "enviados": 0, "candidatos": 0, "pulados": 0, "erros": 0, "detalhe": []}
    if not d.get("ativo") and not dry_run:
        resumo["ignorado"] = "disparos.ativo = false"
        return resumo
    if not dentro_do_horario(d=d) and not forcar_horario:
        resumo["ignorado"] = "fora do horário de disparo"
        return resumo
    agora = datetime.now(timezone.utc)
    if d.get("recarregar_base_minutos") and not dry_run:
        # a rodada precisa da base do momento: o lead entra na primeira rodada depois de completar 24 h (07/12/2026)
        from celeste.jobs import base_leads
        try:
            carga = base_leads.carregar_se_velha(int(d["recarregar_base_minutos"]))
            if carga is not None:
                resumo["base_recarregada"] = {k: carga.get(k) for k in ("elegiveis", "novos", "sairam_da_base", "erro") if k in carga}
        except Exception as e:   # noqa: BLE001
            log.error("recarga da base antes da rodada falhou: %s", e)
            resumo["base_recarregada"] = {"erro": str(e)[:200]}
        if not base_leads.base_em_dia(float(d.get("base_validade_horas", 26)), db):
            # sem uma carga recente da base certa, nada sai: a base antiga tem quem já agendou, saiu ou é de outra regra
            resumo["ignorado"] = "base de leads desatualizada (a carga não terminou bem); nada enviado"
            log.error("disparos: %s", resumo)
            return resumo
    if not dry_run and not _travar(db, agora):
        resumo["ignorado"] = "outra rodada de disparos em andamento"
        return resumo
    try:
        return _rodar_travado(db, d, resumo, agora, dry_run, limite, apenas, sem_limite_diario)
    finally:
        if not dry_run:
            _destravar(db)


def _rodar_travado(db, d: dict, resumo: dict, agora: datetime, dry_run: bool, limite: Optional[int],
                   apenas: Optional[set] = None, sem_limite_diario: bool = False) -> dict:
    ja_hoje = _enviados_hoje(db)
    if sem_limite_diario and limite is not None:
        cota = limite
    else:
        cota = min(int(d["limite_por_execucao"]), limite_do_dia(d) - ja_hoje)
        if limite is not None:
            cota = min(cota, limite)
    if apenas:
        resumo["apenas"] = sorted(apenas)
    if cota <= 0:
        resumo["ignorado"] = f"limite diário atingido ({ja_hoje})"
        return resumo

    precisa_tarde = any(x.get("so_se_horario_livre_hoje_a_tarde") for x in d["passos"])
    tarde = _tarde_livre_hoje(tisaude.TiSaude()) if precisa_tarde and not dry_run else False
    mt = None if dry_run else canal.para_envio(d.get("canal"))   # 25/11/2026: "mktzap" = número oficial, setor da Celeste
    aprovados = None if dry_run else templates_aprovados(mt)   # 06/11/2026: T2 v3 em análise; se não estiver aprovado, sai a reserva (v2)
    # 08/12/2026: a consulta é SEMPRE do mais recente para o mais antigo (é o índice composto que existe no Firestore); para
    # "mais_antigos" a lista é invertida depois de lida. Pedir ASCENDING direto exigia outro índice e derrubou a rodada das 11h (HTTP 500).
    mais_antigos = d.get("priorizar", "mais_recentes") != "mais_recentes"
    consulta = db.collection("leads").where("elegivel", "==", True).where("opt_out", "==", False).order_by("lead_created_at", direction=firestore.Query.DESCENDING)
    teste = numeros_teste(db)
    canal_nome = d.get("canal") or "meta"
    e_mktzap = canal_nome == "mktzap"
    finais = finais_da_rodada(d=d)
    if finais is not None:
        resumo["finais_da_rodada"] = sorted(finais)
    pas = (d.get("passagem") or {}) if e_mktzap else {}
    passagem_ativa = bool(pas.get("ativa")) and not dry_run
    primeiro_template = d["passos"][0]["template"]
    ap = _ApoioPassagem(pas) if passagem_ativa else None
    intervalo = d.get("intervalo_entre_envios_segundos_mktzap") if e_mktzap else None
    intervalo = intervalo or d["intervalo_entre_envios_segundos"]

    def pulo(chave: str) -> None:
        resumo["pulados"] += 1
        resumo[chave] = resumo.get(chave, 0) + 1

    # 07/11/2026: materializa a consulta ANTES do laço. Com o stream aberto durante os envios (4-12 s cada), o gRPC do Firestore
    # estourava o prazo (~5 min, '504 Deadline Exceeded') e a rodada morria no 34º envio com HTTP 500.
    lidos = list(consulta.stream())
    docs = ordenar_fila(lidos[::-1] if mais_antigos else lidos, d)
    for doc in docs:
        if resumo["enviados"] >= cota:
            break
        lead = doc.to_dict()
        if e_teste(lead, teste):   # 27/10/2026: número de teste não entra na esteira
            resumo["pulados"] += 1
            continue
        _completar_resposta_e_entrega(db, lead)
        dec = decidir(lead, agora, tarde, d)
        if not dec:
            resumo["pulados"] += 1
            continue
        if apenas and dec.template not in apenas:
            resumo["pulados"] += 1
            continue
        if e_mktzap and dec.template is not None:
            if canal.fora_do_teste(lead.get("celular")):   # MarketZap em teste: só os números de mktzap.somente_numeros
                pulo("fora_do_teste_mktzap")
                continue
            if (finais is not None and int(str(lead.get("celular") or "0")[-1]) not in finais and no_estoque(lead, d=d)
                    and not recem_perdido(lead, d=d)):   # 08/12/2026: quem virou perdido de ontem para cá vai com qualquer final
                pulo("fora_dos_finais_da_rodada")
                continue
        resumo["candidatos"] += 1
        if dec.template is None:   # esteira encerrada para este lead: só muda o status, nada é enviado
            if not dry_run:
                db.collection("leads").document(doc.id).set({"status_ia": "Sem resposta (esteira encerrada)", "esteira_encerrada_em": agora}, merge=True)
            resumo["encerrados"] = resumo.get("encerrados", 0) + 1
            continue
        nome_tpl = escolher_template(dec.template, d, aprovados)
        if not nome_tpl:
            resumo["pulados"] += 1
            resumo["sem_template_aprovado"] = resumo.get("sem_template_aprovado", 0) + 1
            continue
        if dry_run:
            resumo["enviados"] += 1
            resumo["detalhe"].append({"lead": doc.id[-4:].rjust(len(doc.id), "*"), "template": dec.template, "motivo": dec.motivo})
            continue
        if ja_recebeu_depois(db.collection("leads").document(doc.id).get().to_dict(), lead):
            resumo["pulados"] += 1   # 08/11/2026: a lista é um retrato do início da rodada; outra rodada/pessoa pode ter enviado nesse meio-tempo
            resumo["ja_recebido"] = resumo.get("ja_recebido", 0) + 1
            continue
        av = None
        novo = None
        if e_mktzap and lead_novo.ativo() and int(lead.get("passo") or 0) == 0 and not lead.get("conversa_id"):
            # 14/12/2026 (clínica): lead que a Celeste já atendeu como LEAD NOVO e que agora, 24 h depois e sem consulta, entrou na
            # base de Leads Perdidos. A esteira continua na conversa que ele já tem com ela (nada de segunda conversa nem de
            # "assumir da recepção"); o T1 só sai se a conversa parou e não teve desfecho. Daí em diante conta no funil da Celeste.
            novo = lead_novo.conversa_do_lead_novo(db, lead["celular"])
        if novo is not None:
            campos_novo, motivo_pulo = lead_novo.ao_entrar_na_esteira(novo[0], novo[1], datetime.now(timezone.utc))
            if motivo_pulo is None and ap is not None:
                try:
                    agendados = ap.agendados()
                    idp = passagem.paciente_agendado(ap.ts(), lead["celular"], agendados) if agendados is not None else None
                except Exception as e:   # noqa: BLE001  (TI Saúde fora do ar: não aborda agora)
                    log.warning("lead novo na esteira: TI Saúde não respondeu (%s)", e)
                    idp, motivo_pulo = None, "tisaude_indisponivel"
                if idp is not None:
                    campos_novo.update({"elegivel": False, "saiu_da_base_em": agora, "id_paciente_tisaude": idp,
                                        "motivo_saida": "Já tem consulta marcada no TI Saúde (conferido na rodada)"})
                    motivo_pulo = "agendado_tisaude"
            db.collection("leads").document(doc.id).set(campos_novo, merge=True)
            lead.update(campos_novo)
            if motivo_pulo:
                pulo(motivo_pulo)
                continue
        if novo is None and passagem_ativa and dec.template == primeiro_template and dec.motivo.startswith("passo 1 "):   # não vale para o recontato por status
            # 07/12/2026: primeiro contato no número oficial = passagem recepção → Celeste (TI Saúde, conversa da recepção, triagem)
            try:
                av = passagem.avaliar(lead, datetime.now(timezone.utc), mz=mt.mz, ts=ap.ts(), agendados=ap.agendados(), cliente=ap.cliente())
            except Exception as e:   # noqa: BLE001
                resumo["erros"] += 1
                log.warning("passagem: falha ao avaliar o lead: %s", e)
                db.collection("leads").document(doc.id).set({"ultimo_erro_envio": f"passagem: {str(e)[:260]}", "ultimo_erro_em": agora}, merge=True)
                continue
            if av.campos_lead:
                db.collection("leads").document(doc.id).set(av.campos_lead, merge=True)
            resumo["custo_triagem_usd"] = round(resumo.get("custo_triagem_usd", 0.0) + float((av.campos_lead.get("triagem") or {}).get("custo_usd") or 0), 5)
            if av.acao == "pular":
                pulo(av.motivo)
                continue
            if av.acao == "contexto":
                try:
                    conv_id = passagem.assumir_por_contexto(db, mt, doc.id, lead, av, datetime.now(timezone.utc))
                    ap.continuar(conv_id)
                except Exception as e:   # noqa: BLE001
                    resumo["erros"] += 1
                    log.warning("passagem: falha ao assumir a conversa pelo contexto: %s", e)
                    db.collection("leads").document(doc.id).set({"ultimo_erro_envio": f"passagem: {str(e)[:260]}", "ultimo_erro_em": agora}, merge=True)
                    continue
                resumo["assumidos_pelo_contexto"] = resumo.get("assumidos_pelo_contexto", 0) + 1
                resumo["enviados"] += 1   # conta na cota da rodada e no limite do dia, como um template
                db.collection("disparos_diarios").document(datetime.now(FUSO).strftime("%Y-%m-%d")).set(
                    {"enviados": firestore.Increment(1), "assumidos_pelo_contexto": firestore.Increment(1)}, merge=True)
                time.sleep(random.uniform(*intervalo))
                continue
        extras = _extras_template(dec.template, tarde, lead)
        if e_mktzap:   # 08/12/2026: o send-hsm do MarketZap exige o nome do contato
            mt.nome_contato = str(lead.get("nome") or "").strip() or None
        try:
            wamid = mt.enviar_template(lead["celular"], nome_tpl, templates_texto.parametros(dec.template, nomes.nome_para_chamar(lead), **extras),
                                       imagem_cabecalho=templates_texto.TEMPLATES[dec.template].get("imagem"))
        except Exception as e:
            resumo["erros"] += 1
            log.warning("falha ao enviar %s para lead: %s", dec.template, e)
            db.collection("leads").document(doc.id).set({"ultimo_erro_envio": str(e)[:300], "ultimo_erro_em": agora}, merge=True)
            continue
        conv_id = _registrar_envio(db, doc.id, lead, dec, nome_tpl, wamid, datetime.now(timezone.utc), extras,
                                   campos_canal(mt))   # 09/11/2026: hora real do envio, não a do início da rodada
        if av is not None:
            try:
                passagem.anexar_ao_template(db, conv_id, av)   # a conversa da recepção entra como histórico da Celeste
            except Exception as e:   # noqa: BLE001  (o template já saiu; o histórico é só contexto)
                log.warning("passagem: não anexou a conversa da recepção à conversa %s: %s", conv_id, e)
        resumo["enviados"] += 1
        time.sleep(random.uniform(*intervalo))
    log.info("disparos: %s", resumo)
    return resumo


class _ApoioPassagem:
    """O que a passagem precisa, criado só quando o primeiro lead da rodada pede (e uma vez por rodada)."""

    def __init__(self, pas: dict):
        self.pas = pas
        self._ts = self._agendados = self._cliente = self._tok = None
        self._tem_agendados = False

    def ts(self):
        self._ts = self._ts or tisaude.TiSaude()
        return self._ts

    def agendados(self) -> Optional[set]:
        """Pacientes com horário marcado no TI Saúde (uma consulta à agenda por rodada). None = conferência desligada."""
        if not self.pas.get("conferir_tisaude", True):
            return None
        if not self._tem_agendados:
            self._agendados, self._tem_agendados = passagem.agendados_tisaude(self.ts()), True
        return self._agendados

    def cliente(self):
        if self._cliente is None:
            import anthropic
            self._cliente = anthropic.Anthropic(api_key=config.segredo("ANTHROPIC_API_KEY"), max_retries=1, timeout=60.0)
        return self._cliente

    def continuar(self, conversa_id: str) -> None:
        """Pede ao orquestrador a fala da Celeste na conversa que ela acabou de assumir."""
        import os
        url = os.environ.get("URL_ORQUESTRADOR", "")
        if not url:
            raise RuntimeError("URL_ORQUESTRADOR não definida: a conversa foi assumida, mas a Celeste não foi chamada")
        if self._tok is None:
            from google.auth.transport.requests import Request as GRequest
            from google.oauth2 import id_token
            self._tok = id_token.fetch_id_token(GRequest(), url)
        passagem.pedir_continuacao(url, conversa_id, self._tok)


def campos_canal(mt) -> dict:
    """Campos de canal da conversa (25/11/2026): MarketZap grava canal + atendimento; Meta não grava nada (padrão)."""
    f = getattr(mt, "campos_conversa", None)
    return f() if callable(f) else {}


def _registrar_envio(db, lead_id: str, lead: dict, dec: Decisao, nome_tpl: str, wamid: str, agora: datetime, extras: dict,
                     campos_conv: Optional[dict] = None) -> str:
    d = config.parametros()["disparos"]
    status = d["status_apos_template"][dec.template]
    campos_conv = campos_conv or {}
    conv_id = lead.get("conversa_id")
    conv_ref = db.collection("conversas").document(conv_id) if conv_id else None
    atual = (conv_ref.get().to_dict() or {}) if conv_ref else {}
    # 25/11/2026: conversa aberta em OUTRO canal (número atual × oficial) não recebe o template; nasce uma conversa no canal novo
    if not conv_ref or not atual.get("aberta") or (atual.get("canal") or "meta") != campos_conv.get("canal", "meta"):
        conv_ref = db.collection("conversas").document()
        conv_ref.set({"contato": lead["celular"], "nome": lead.get("nome"), "frente": "leads_perdidos", "modo": "ia",
                      "status": status, "aberta": True, "criado_em": agora, "origem": "disparo", "template_origem": dec.template,
                      "primeira_msg_celeste_em": agora,
                      "ciclo": next((x["ciclo"] for x in d["passos"] if x["template"] == dec.template), None)})
        conv_id = conv_ref.id
    if campos_conv:
        conv_ref.set(campos_conv, merge=True)
    db.collection("contatos").document(lead["celular"]).set(
        {"telefone": lead["celular"], "nome": lead.get("nome"), "origem": "leads_perdidos", "opt_out": False, "criado_em": agora}, merge=True)
    conv_ref.collection("mensagens").document(wamid).set({
        "direcao": "template", "tipo": "template", "template": nome_tpl, "codigo": dec.template,
        "texto": templates_texto.renderizar(dec.template, nomes.nome_para_chamar(lead), **extras),
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    conv_ref.set({"status": status, "ultimo_template_em": agora, "template_origem": dec.template,
                  "ultima": {"texto": f"[template {dec.template}] " + templates_texto.TEMPLATES[dec.template]["corpo"][:120], "direcao": "template", "tipo": "template", "em": agora}}, merge=True)
    db.collection("leads").document(lead_id).set({
        "status_ia": status, "passo": dec.novo_passo, "ciclos": dec.novo_ciclo, "ultimo_template_em": agora, "conversa_id": conv_id,
        "canal_esteira": campos_conv.get("canal", "meta"),   # 07/12/2026: em que número a esteira deste lead está
        "templates_enviados": firestore.ArrayUnion([{"codigo": dec.template, "template": nome_tpl, "em": agora, "wamid": wamid, "motivo": dec.motivo}]),
        "proximo_recontato_em": None}, merge=True)
    hoje = datetime.now(FUSO).strftime("%Y-%m-%d")
    db.collection("disparos_diarios").document(hoje).set(
        {"enviados": firestore.Increment(1), f"por_template.{dec.template}": firestore.Increment(1)}, merge=True)
    return conv_id
