# -*- coding: utf-8 -*-
"""Passagem recepção → Celeste no MarketZap (decisão da clínica, 07/12/2026).

O Lead Perdido da Celeste (24 h corridas sem agendar, celular de final 0 a 4) sai da caixinha da recepção e vai para a dela,
mesmo que uma atendente esteja no atendimento. Para cada lead, na rodada (11h e 20h):

  1. TI Saúde, na hora: se o celular já tem consulta marcada, a Celeste não aborda;
  2. MarketZap, na hora: situação do atendimento (aberto? setor? quem falou por último e quando?) e a conversa da recepção;
  3. triagem (modelo barato) da conversa da recepção: vale assumir? + resumo do que já foi dito;
  4. como entrar:
       • conversa AO VIVO (alguém escreveu nos últimos 30 min) → espera a próxima passada da rodada;
       • atendimento aberto e JANELA de 24 h aberta (o lead falou há menos de 24 h) → sem template e sem apresentação:
         o atendimento vem para o setor da Celeste e ela continua no mesmo contexto;
       • nos outros casos → template de primeiro contato (o atendimento também vem para o setor dela).

Nada aqui escreve nas tabelas da clínica. O estado fica em `leads/{celular}` (campo `triagem`) e na conversa da Celeste.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from google.cloud import firestore

from celeste.comum import config, telefones

log = logging.getLogger(__name__)
FUSO = ZoneInfo(config.FUSO)

MIDIA = {"image": "imagem", "voice": "áudio", "audio": "áudio", "video": "vídeo", "pdf": "documento PDF", "document": "documento",
         "sticker": "figurinha", "contacts": "contato", "location": "localização"}


def cfg() -> dict:
    return config.parametros()["disparos"].get("passagem") or {}


# ----------------------------------------------------------------- conversa da recepção (MarketZap)
def _quando(v: Any) -> Optional[datetime]:
    """'2026-12-04T17:50:40.000Z' → datetime com fuso (UTC)."""
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _json(v: Any) -> Any:
    if not isinstance(v, str):
        return v
    try:
        return json.loads(v)
    except ValueError:
        return v


def _da_celeste(user_id) -> bool:
    """09/12/2026: com a Celeste como Responsável, o que sai em nome do usuário dela não é mensagem de atendente."""
    from celeste.ferramentas import canal as _canal
    try:
        return int(user_id) == _canal.usuario_celeste()
    except (TypeError, ValueError):
        return False


def normalizar(mensagens: list[dict]) -> list[dict]:
    """Mensagens do MarketZap → [{id, em, quem, tipo, texto}], em ordem. quem = lead | atendente | automatica
    (automática = robô de entrada, template de campanha ou a própria Celeste: saiu sem usuário)."""
    saida = []
    for m in mensagens or []:
        em = _quando(m.get("created_at") or m.get("received_at"))
        if em is None:
            continue
        meta = _json(m.get("metadata")) if m.get("metadata") else {}
        meta = meta if isinstance(meta, dict) else {}
        tipo = str(meta.get("type") or "text")
        corpo = _json(m.get("message")) if m.get("is_json") else m.get("message")
        if isinstance(corpo, dict):
            corpo = corpo.get("text") or corpo.get("body") or corpo.get("caption") or corpo.get("message") or ""
        texto = str(corpo or "").strip()
        if tipo != "text":
            legenda = str(meta.get("caption") or "").strip()
            texto = f"[{MIDIA.get(tipo, tipo)}]" + (f" {legenda}" if legenda else "")
        elif meta.get("hsm"):
            texto = f"[template] {texto}"
        if not texto:
            continue
        if not m.get("sent_by_operator"):
            quem = "lead"
        elif m.get("sent_by_auto") or not m.get("user_id") or _da_celeste(m.get("user_id")):
            quem = "automatica"
        else:
            quem = "atendente"
        saida.append({"id": m.get("id"), "em": em, "quem": quem, "tipo": tipo, "texto": texto, "user_id": m.get("user_id")})
    saida.sort(key=lambda x: (x["em"], x["id"] or 0))
    return saida


@dataclass
class Estado:
    """Situação do atendimento do lead no MarketZap, lida na hora."""
    atendimento: Optional[dict] = None
    mensagens: list[dict] = field(default_factory=list)

    @property
    def aberto(self) -> bool:
        return bool(self.atendimento) and not self.atendimento.get("closed_at")

    @property
    def ultima_em(self) -> Optional[datetime]:
        return self.mensagens[-1]["em"] if self.mensagens else None

    @property
    def ultima_do_lead_em(self) -> Optional[datetime]:
        return next((m["em"] for m in reversed(self.mensagens) if m["quem"] == "lead"), None)

    def janela_aberta(self, agora: datetime, horas: float = 23.5) -> bool:
        """Janela de 24 h do WhatsApp (com folga de 30 min): o lead escreveu há menos de `horas`."""
        u = self.ultima_do_lead_em
        return u is not None and agora - u < timedelta(hours=horas)

    def ao_vivo(self, agora: datetime, minutos: float = 30) -> bool:
        """Alguém (lead ou atendente) escreveu nos últimos `minutos`: a Celeste não corta a conversa no meio."""
        u = self.ultima_em
        return u is not None and agora - u < timedelta(minutes=minutos)

    @property
    def ultima_do_atendente_em(self) -> Optional[datetime]:
        return next((m["em"] for m in reversed(self.mensagens) if m["quem"] == "atendente"), None)

    def equipe_recente(self, agora: datetime, horas: float = 24) -> bool:
        """08/12/2026 (clínica): alguém da equipe escreveu nas últimas `horas`: o atendimento é dela, a Celeste não entra."""
        u = self.ultima_do_atendente_em
        return horas > 0 and u is not None and agora - u < timedelta(hours=horas)

    def teve_atendente(self) -> bool:
        return any(m["quem"] == "atendente" for m in self.mensagens)


def ler_estado(mz, lead: dict, dias_de_conversa: int = 45) -> Estado:
    """Atendimento do lead (pelo protocolo que veio da base) e as mensagens dele. Sem protocolo: estado vazio (segue por template)."""
    protocolo, history_id = lead.get("mktzap_protocolo"), lead.get("mktzap_history_id")
    if not protocolo:
        return Estado()
    # 08/12/2026: sem período, o MarketZap só acha atendimento dos últimos 30 dias (HTTP 400 DateRangeRequired): na rodada das 11h20
    # a passagem falhou para 583 leads do estoque. O atendimento da base nasce junto com o lead; a busca parte de 2 dias antes
    criado = lead.get("lead_created_at")
    desde_criacao = (criado if isinstance(criado, datetime) else datetime.now(timezone.utc) - timedelta(days=135)) - timedelta(days=2)
    lista = mz.atendimentos(protocolo=str(protocolo), criados_desde=desde_criacao)
    h = next((a for a in lista if history_id and a.get("id") == history_id), lista[0] if lista else None)
    if h is None:
        return Estado()
    desde = datetime.now(timezone.utc) - timedelta(days=dias_de_conversa)
    return Estado(h, normalizar(mz.mensagens(h["id"], desde=desde)))


def transcricao(mensagens: list[dict], ultimas: int = 60, max_caracteres: int = 7000) -> str:
    rotulo = {"lead": "LEAD", "atendente": "ATENDENTE", "automatica": "AUTOMÁTICA"}
    linhas = [f"[{m['em'].astimezone(FUSO).strftime('%d/%m %H:%M')}] {rotulo[m['quem']]}: {m['texto'][:600]}" for m in mensagens[-ultimas:]]
    texto = "\n".join(linhas)
    return texto[-max_caracteres:] if len(texto) > max_caracteres else texto


# ----------------------------------------------------------------- triagem
TRIAGEM_SYSTEM = """Você faz a triagem de conversas de WhatsApp da recepção de uma clínica médica (tricologia: cabelo e couro cabeludo).
Cada conversa é de um contato que procurou a clínica e NÃO agendou consulta até agora. Uma assistente virtual (a Celeste) vai
assumir essas conversas para tentar o agendamento. Sua tarefa: ler a conversa e dizer se a Celeste DEVE assumir, e resumir o que já foi dito.

A Celeste NÃO deve assumir (assumir=false) quando a conversa mostra claramente que:
- "recusou": o contato disse que não quer, não tem interesse, pediu para não receber mais mensagens, ou já resolveu em outro lugar;
- "ja_agendou": a consulta já foi marcada ou confirmada nesta conversa (dia e horário combinados);
- "ja_paciente": é paciente da clínica tratando de retorno, tratamento em andamento, receita, exame, medicação, pagamento de tratamento;
- "nao_e_lead": fornecedor, vendedor, candidato a vaga, engano, spam, assunto que não é consulta para si ou para alguém da família;
- "retorno_combinado": o contato disse QUANDO volta a falar ou a marcar, com uma data ou um período definido ("em janeiro",
  "depois das férias", "mês que vem", "depois do dia 10", "semana que vem"), e a conversa parou aí. Preencha "retorno_em" com o
  primeiro dia desse período (AAAA-MM-DD), contando a partir de HOJE. "Vou ver e te retorno", "vou pensar", sem dizer quando,
  NÃO é retorno combinado (é lead_em_aberto).
Em todos os outros casos a Celeste deve assumir (assumir=true), com motivo "lead_em_aberto": pediu informação, perguntou valor,
achou caro, disse que ia pensar, ficou de retornar sem dizer quando, parou de responder, ou a recepção nem respondeu. Na dúvida, assumir=true.
Conversa vazia ou só com mensagens automáticas: assumir=true, motivo "sem_conversa".

Responda SOMENTE com um JSON, sem texto antes ou depois:
{"assumir": true|false, "motivo": "lead_em_aberto|sem_conversa|recusou|ja_agendou|ja_paciente|nao_e_lead|retorno_combinado",
 "retorno_em": "AAAA-MM-DD, só no motivo retorno_combinado; senão null",
 "resumo": "até 4 frases: o que o contato procura (queixa, para quem), o que a recepção já informou (valor, modalidades, horários), objeções ou dúvidas dele",
 "pendencia": "1 frase: o que ficou em aberto por último (pergunta sem resposta, de quem é a vez de falar)",
 "nome_atendente": "primeiro nome com que a atendente se apresentou, ou null"}"""

MOTIVOS = {"lead_em_aberto", "sem_conversa", "recusou", "ja_agendou", "ja_paciente", "nao_e_lead", "retorno_combinado"}
STATUS_RETORNO = "Vamos retornar na data solicitada"


def data_do_retorno(tri: Optional[dict], hoje: date) -> Optional[date]:
    """21/12/2026 (clínica, caso real): a lead combinou com a recepção voltar em janeiro e recebeu três templates em dezembro.
    Dia em que a Celeste retoma: o que a triagem leu na conversa, nunca antes de amanhã, e nunca dentro do recesso (vai para o
    dia da volta). None = não há retorno combinado com data que dê para usar (o lead segue como lead em aberto)."""
    if not tri or tri.get("motivo") != "retorno_combinado":
        return None
    try:
        dia = date.fromisoformat(str(tri.get("retorno_em") or "")[:10])
    except ValueError:
        return None
    if dia <= hoje or dia > hoje + timedelta(days=180):
        return None
    r = (config.parametros().get("clinica") or {}).get("recesso_fim_de_ano") or {}
    try:
        ultimo, volta = date.fromisoformat(str(r.get("ultimo_dia_atendimento"))), date.fromisoformat(str(r.get("retorno")))
        if ultimo < dia < volta:
            dia = volta
    except ValueError:
        pass
    return dia


def _parse_triagem(texto: str) -> Optional[dict]:
    m = re.search(r"\{.*\}", texto or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(d, dict) or "assumir" not in d:
        return None
    motivo = str(d.get("motivo") or "").strip()
    retorno = str(d.get("retorno_em") or "").strip()[:10] if motivo == "retorno_combinado" else ""
    if motivo == "retorno_combinado" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", retorno):
        motivo, d["assumir"] = "lead_em_aberto", True   # sem data não dá para combinar nada: segue como lead em aberto
    elif motivo == "retorno_combinado":
        d["assumir"] = False
    return {"assumir": bool(d["assumir"]), "motivo": motivo if motivo in MOTIVOS else ("lead_em_aberto" if d["assumir"] else "outro"),
            "retorno_em": retorno or None,
            "resumo": str(d.get("resumo") or "").strip()[:900], "pendencia": str(d.get("pendencia") or "").strip()[:300],
            "nome_atendente": (str(d["nome_atendente"]).strip()[:40] if d.get("nome_atendente") else None)}


def triar(cliente, mensagens: list[dict], agora: Optional[datetime] = None) -> dict:
    """Lê a conversa da recepção e decide se a Celeste assume. Sem conversa: assume, sem chamar o modelo (custo zero).
    Falha do modelo ou resposta inválida: `erro` preenchido e assumir=None (o lead fica para a próxima passada)."""
    agora = agora or datetime.now(timezone.utc)
    base = {"em": agora, "mensagens": len(mensagens), "ultima_msg_em": mensagens[-1]["em"] if mensagens else None, "custo_usd": 0.0}
    if not any(m["quem"] in ("lead", "atendente") for m in mensagens):
        return {**base, "assumir": True, "motivo": "sem_conversa", "resumo": "", "pendencia": "", "nome_atendente": None, "modelo": None}
    modelo = config.parametros()["modelos"].get("triagem", "claude-haiku-5-5")
    try:
        resp = cliente.messages.create(
            model=modelo, max_tokens=500, thinking={"type": "disabled"}, output_config={"effort": "low"},
            system=[{"type": "text", "text": TRIAGEM_SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": f"HOJE: {agora.astimezone(FUSO).strftime('%Y-%m-%d')}\n\nCONVERSA (hora de São Paulo):\n" + transcricao(mensagens) + "\n\nJSON:"}])
    except Exception as e:   # noqa: BLE001
        log.warning("triagem: modelo falhou (%s)", e)
        return {**base, "assumir": None, "erro": f"{type(e).__name__}: {str(e)[:160]}", "modelo": modelo}
    texto = "".join(getattr(b, "text", "") for b in getattr(resp, "content", []) or [])
    precos = config.parametros()["modelos"]["precos_usd_por_milhao"].get(modelo, {})
    u = getattr(resp, "usage", None)
    custo = sum((getattr(u, k, 0) or 0) * precos.get(p, 0) / 1_000_000 for k, p in (
        ("input_tokens", "entrada"), ("output_tokens", "saida"), ("cache_read_input_tokens", "cache_leitura"),
        ("cache_creation_input_tokens", "cache_escrita")))
    r = _parse_triagem(texto)
    if r is None:
        log.warning("triagem: resposta sem JSON válido (%r)", (texto or "")[:160])
        return {**base, "assumir": None, "erro": "resposta sem JSON válido", "modelo": modelo, "custo_usd": round(custo, 6)}
    return {**base, **r, "modelo": modelo, "custo_usd": round(custo, 6)}


def triagem_vale(tri: Optional[dict], estado: Estado) -> bool:
    """A triagem guardada no lead ainda serve? Só se foi concluída e nenhuma mensagem nova chegou depois dela."""
    if not tri or tri.get("assumir") is None:
        return False
    ultima, vista = estado.ultima_em, _quando(tri.get("ultima_msg_em"))
    return ultima is None or (vista is not None and ultima <= vista)


# ----------------------------------------------------------------- TI Saúde
def agendados_tisaude(ts, dias: int = 180) -> set[int]:
    """Ids dos pacientes com consulta ou procedimento marcado de ontem em diante (todas as agendas da Celeste)."""
    from celeste.ferramentas import tisaude as _ts
    hoje = datetime.now(FUSO).date()
    ids: set[int] = set()
    for prof in _ts.profissionais():
        for a in ts.agenda(prof, hoje - timedelta(days=1), hoje + timedelta(days=dias)):
            if a.get("status") in _ts.STATUS_OCUPA and not a.get("deletado") and a.get("idPcte"):
                ids.add(int(a["idPcte"]))
    return ids


def paciente_agendado(ts, celular: str, agendados: set[int]) -> Optional[int]:
    """Id do paciente deste celular que já tem horário marcado no TI Saúde, ou None."""
    for p in ts.listar_por_celular(celular):
        try:
            if int(p.get("id")) in agendados:
                return int(p["id"])
        except (TypeError, ValueError):
            continue
    return None


# ----------------------------------------------------------------- decisão por lead
@dataclass
class Avaliacao:
    acao: str                          # "template" | "contexto" | "pular"
    motivo: str = ""                   # quando pular: agendado_tisaude | triagem_nao_assumir | triagem_pendente | ao_vivo
    estado: Optional[Estado] = None
    triagem: Optional[dict] = None
    campos_lead: dict = field(default_factory=dict)   # o que gravar em leads/{celular}


def setores_protegidos() -> set[int]:
    """Setores do MarketZap de onde a Celeste nunca tira um atendimento (08/12/2026: Médicos e Gerência)."""
    return {int(x) for x in (config.parametros().get("mktzap", {}).get("setores_protegidos") or [])}


def avaliar(lead: dict, agora: datetime, *, mz, ts, agendados: Optional[set[int]], cliente) -> Avaliacao:
    """Primeiro contato da Celeste com um lead no número oficial: aborda? por template ou continuando a conversa?"""
    c = cfg()
    from celeste.ferramentas import canal as _canal
    if _canal.nunca_atender(lead.get("celular") or ""):   # 09/12/2026 (clínica): número da equipe, nunca abordar nem puxar
        return Avaliacao("pular", "nunca_atender")
    if agendados is not None:
        try:
            idp = paciente_agendado(ts, lead["celular"], agendados)
        except Exception as e:   # noqa: BLE001  (TI Saúde fora do ar: não aborda agora; tenta na próxima passada)
            log.warning("passagem: TI Saúde não respondeu (%s); lead fica para a próxima passada", e)
            return Avaliacao("pular", "tisaude_indisponivel")
        if idp is not None:
            return Avaliacao("pular", "agendado_tisaude", campos_lead={
                "elegivel": False, "saiu_da_base_em": agora, "motivo_saida": "Já tem consulta marcada no TI Saúde (conferido na rodada)",
                "id_paciente_tisaude": idp})
    estado = ler_estado(mz, lead)
    if estado.aberto and estado.ao_vivo(agora, float(c.get("protecao_ao_vivo_minutos", 30))):
        return Avaliacao("pular", "ao_vivo", estado)   # conversa em andamento: nem gasta a triagem; tenta na próxima passada da rodada
    # 08/12/2026 (clínica, caso real): a Celeste tirou da caixa dos Médicos uma lead que a Dra. Erica atendia no mesmo dia (3 h antes).
    # Atendimento aberto em setor protegido (Médicos, Gerência) nunca é assumido; e se alguém da equipe escreveu nas últimas
    # `protecao_equipe_horas`, a Celeste não entra (o lead volta a ser avaliado nas próximas rodadas)
    if estado.aberto and int(estado.atendimento.get("sector_id") or 0) in setores_protegidos():
        return Avaliacao("pular", "setor_protegido", estado)
    if estado.equipe_recente(agora, float(c.get("protecao_equipe_horas", 24))):
        return Avaliacao("pular", "equipe_recente", estado)
    tri = lead.get("triagem")
    campos: dict = {}
    if not triagem_vale(tri, estado):
        tri = triar(cliente, estado.mensagens, agora)
        campos["triagem"] = tri
    if tri.get("assumir") is None:
        return Avaliacao("pular", "triagem_pendente", estado, tri, campos)
    if tri.get("motivo") == "retorno_combinado":
        dia = data_do_retorno(tri, agora.astimezone(FUSO).date())
        if dia is None:   # a data já passou (ou não serve): vale como lead em aberto, a Celeste aborda
            tri = {**tri, "assumir": True}
        else:
            # sai da esteira de templates; no dia combinado o job de retornos envia o "como combinamos, estou retomando"
            campos.update({"status_ia": STATUS_RETORNO, "proximo_recontato_em": dia.isoformat(), "retorno_combinado_com_recepcao_em": agora})
            return Avaliacao("pular", "retorno_combinado", estado, tri, campos)
    if not tri["assumir"]:
        return Avaliacao("pular", "triagem_nao_assumir", estado, tri, campos)
    if estado.aberto and estado.janela_aberta(agora) and c.get("continuar_pelo_contexto", True):
        return Avaliacao("contexto", "", estado, tri, campos)
    return Avaliacao("template", "", estado, tri, campos)


# ----------------------------------------------------------------- gravação na conversa da Celeste
def campos_contexto(tri: Optional[dict]) -> dict:
    """Resumo da triagem que a Celeste lê no contexto do lead (prompt.contexto_lead)."""
    tri = tri or {}
    campos = {"resumo_recepcao": tri.get("resumo") or None, "pendencia_recepcao": tri.get("pendencia") or None,
              "atendente_anterior": tri.get("nome_atendente") or None}
    return {k: v for k, v in campos.items() if v}


def importar_conversa(conv_ref, mensagens: list[dict], ultimas: int = 60) -> int:
    """Grava a conversa da recepção na conversa da Celeste, como histórico (`importada`): ela lê o que já foi dito e não repete.
    O lead fica como `lead`; a atendente e as mensagens automáticas, como `humano` (o modelo vê "enviada por uma pessoa da equipe")."""
    n = 0
    lote = conv_ref._client.batch() if hasattr(conv_ref, "_client") else None
    for m in mensagens[-ultimas:]:
        doc = conv_ref.collection("mensagens").document(f"mz-{m['id']}")
        dados = {"direcao": "lead" if m["quem"] == "lead" else "humano", "tipo": "text", "texto": m["texto"],
                 "autor": {"atendente": "recepção", "automatica": "automática"}.get(m["quem"]), "importada": True,
                 "recebido_em": m["em"], "gravado_em": m["em"]}
        if lote is not None:
            lote.set(doc, dados)
        else:
            doc.set(dados)
        n += 1
    if lote is not None and n:
        lote.commit()
    return n


def anexar_ao_template(db, conversa_id: Optional[str], av: Avaliacao) -> None:
    """Lead abordado por template: a conversa da recepção entra como histórico e o resumo da triagem como contexto.
    NÃO marca que o lead respondeu (as mensagens importadas são anteriores ao template; a esteira segue normal)."""
    if not conversa_id or av.estado is None:
        return
    ref = db.collection("conversas").document(conversa_id)
    n = importar_conversa(ref, av.estado.mensagens)
    campos = campos_contexto(av.triagem)
    if n:
        campos["conversa_recepcao_importada"] = n
    if campos:
        ref.set(campos, merge=True)


def assumir_por_contexto(db, canal_mz, lead_id: str, lead: dict, av: Avaliacao, agora: datetime, teste: bool = False) -> str:
    """Janela aberta: sem template. O atendimento vem para o setor da Celeste (sem operador), nasce a conversa dela com o
    histórico da recepção, e o orquestrador continua de onde parou (sem apresentação). Devolve o id da conversa.
    teste=True (ensaio com número de teste): a conversa nasce marcada como teste e nada é gravado em `leads`."""
    estado = av.estado
    canal_mz.atendimento, canal_mz.setor_anterior, canal_mz.operador_removido = dict(estado.atendimento), None, None
    if not canal_mz.trazer_para_celeste():
        raise RuntimeError("o atendimento não ficou no setor da Celeste")
    ultima_lead = estado.ultima_do_lead_em
    ult = estado.mensagens[-1]
    conv_ref = db.collection("conversas").document()
    conv_ref.set({
        "contato": lead["celular"], "nome": lead.get("nome"), "frente": "leads_perdidos", "modo": "ia", "status": "Em conversa",
        "aberta": True, "criado_em": agora, "origem": "passagem", "assumida_da_recepcao": True, "assumida_em": agora,
        "primeira_msg_lead_em": next((m["em"] for m in estado.mensagens if m["quem"] == "lead"), None),
        "ultima_msg_lead_em": ultima_lead, "janela_24h_ate": ultima_lead + timedelta(hours=24) if ultima_lead else None,
        "ultima": {"texto": ult["texto"][:160], "direcao": "lead" if ult["quem"] == "lead" else "humano", "tipo": "text", "em": ult["em"]},
        "pendente_resposta": True, **({"teste": True} if teste else {}), **campos_contexto(av.triagem), **canal_mz.campos_conversa()})
    importar_conversa(conv_ref, estado.mensagens)
    if teste:
        return conv_ref.id
    db.collection("contatos").document(lead["celular"]).set(
        {"telefone": lead["celular"], "nome": lead.get("nome"), "origem": "leads_perdidos", "opt_out": False, "criado_em": agora}, merge=True)
    db.collection("leads").document(lead_id).set({
        "status_ia": "Em conversa", "passo": max(1, int(lead.get("passo") or 0)), "conversa_id": conv_ref.id, "canal_esteira": "mktzap",
        "assumido_por_contexto_em": agora, "ultima_msg_lead_em": ultima_lead}, merge=True)
    return conv_ref.id


def pedir_continuacao(url_orquestrador: str, conversa_id: str, token: Optional[str] = None, http=None) -> dict:
    """Pede ao orquestrador a fala da Celeste numa conversa assumida (não há mensagem nova do lead para disparar a resposta)."""
    import requests
    http = http or requests
    versao = datetime.now(timezone.utc).isoformat()
    r = http.post(f"{url_orquestrador}/responder", json={"conversa_id": conversa_id, "versao": versao, "continuar": True},
                  headers={"Authorization": f"Bearer {token}"} if token else {}, timeout=300)
    r.raise_for_status()
    return r.json()
