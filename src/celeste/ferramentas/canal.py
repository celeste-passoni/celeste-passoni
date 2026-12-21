# -*- coding: utf-8 -*-
"""Canal de saída de uma conversa: Meta (número atual da Celeste) ou MarketZap (número oficial, setor da Celeste).

25/11/2026: `CanalMktZap` tem a mesma interface da classe `meta.Meta` (enviar_texto, enviar_template, baixar_midia…),
então o orquestrador e os jobs só escolhem o canal pela conversa (`conv["canal"]`) e seguem iguais.
Regras do MarketZap (decisões do usuário, 25/11/2026):
- todo template da Celeste leva o atendimento para o SETOR DELA (setor_celeste_id), mesmo que o lead já tenha atendimento aberto
  com uma pessoa da equipe: o atendimento é movido e fica sem operador (senão o MarketZap o devolve ao setor da atendente quando o
  lead responde; teste de 25/11/2026);
- a Celeste só responde se o atendimento continuar aberto e no setor dela;
- passar para a equipe = mudar para o setor de passagem (Comercial - resgate) e tirar do modo automático;
- a entrada continua pelo webhook da Meta; a mídia recebida é baixada pela Meta com o phone_number_id do número oficial
  (funciona: teste de áudio de 25/11/2026). "Lida" não: o app da Celeste não tem permissão de envio nesse número (code 10).
- texto: o send-message-waent recusa mais de 255 caracteres (HTTP 422, teste de 25/11/2026); textos maiores saem em
  mensagens seguidas, quebradas em parágrafo, frase ou palavra (`dividir_texto`).
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any, Callable, Optional

from celeste.comum import config, telefones
from celeste.ferramentas import meta
from celeste.ferramentas.mktzap import MktZap, MktZapErro, atendimento_aberto, desde_minutos

log = logging.getLogger(__name__)


def cfg() -> dict:
    return config.parametros()["mktzap"]


def usuario_celeste() -> int:
    """Usuário "Celeste" do MarketZap (o mesmo que assina o fechamento do opt-out)."""
    c = cfg()
    return int(c.get("usuario_celeste_id") or (c.get("finalizar_opt_out") or {}).get("usuario_id") or 0)


def responsavel_ativo() -> bool:
    """09/12/2026 (clínica): a Celeste aparece como Responsável nos atendimentos dela."""
    return bool(cfg().get("celeste_responsavel"))


def setor_da_passagem(motivo: Optional[str]) -> int:
    """Setor da equipe para onde vai o atendimento encaminhado: o do motivo (`mktzap.setor_por_motivo`) ou o de passagem."""
    return int((cfg().get("setor_por_motivo") or {}).get(motivo or "") or cfg()["setor_passagem_id"])


def nunca_atender(telefone: str) -> bool:
    """09/12/2026 (clínica): números da equipe que a Celeste nunca atende nem puxa no número oficial (mktzap.nunca_atender)."""
    bloqueados = {re.sub(r"\D", "", str(x))[-11:] for x in (cfg().get("nunca_atender") or [])}
    digitos = re.sub(r"\D", "", str(telefone or ""))
    return bool(bloqueados and digitos) and any(re.sub(r"\D", "", n)[-11:] in bloqueados for n in set(telefones.variantes(digitos)) | {digitos})


def _tamanho(texto: str) -> int:
    """Tamanho como o MarketZap (JavaScript) conta: unidades UTF-16, então emoji vale 2."""
    return len(texto.encode("utf-16-le")) // 2


def _cortar(texto: str, limite: int) -> list[str]:
    """Pedaço maior que o limite: quebra por frase, depois por palavra, e só em último caso no meio."""
    for padrao in (r"(?<=[.!?…])\s+", r"\s+"):
        partes: list[str] = []
        for x in (y for y in re.split(padrao, texto) if y):
            if partes and not re.search(r"\w", x) and _tamanho(partes[-1] + " " + x) <= limite:
                partes[-1] += " " + x   # emoji ou pontuação solta fica com a frase de antes, não vira mensagem sozinha
            else:
                partes.append(x)
        if len(partes) > 1:
            return _juntar(partes, " ", limite)
    pedacos, atual = [], ""
    for ch in texto:
        if atual and _tamanho(atual + ch) > limite:
            pedacos.append(atual)
            atual = ""
        atual += ch
    return pedacos + ([atual] if atual else [])


def _juntar(partes: list[str], sep: str, limite: int) -> list[str]:
    saida: list[str] = []
    for parte in partes:
        if _tamanho(parte) > limite:
            saida.extend(_cortar(parte, limite))
        elif saida and _tamanho(saida[-1] + sep + parte) <= limite:
            saida[-1] = saida[-1] + sep + parte
        else:
            saida.append(parte)
    return saida


def dividir_texto(texto: str, limite: Optional[int] = None) -> list[str]:
    """Quebra o texto em pedaços que caibam no limite do MarketZap, preferindo parágrafo, depois linha, frase e palavra."""
    limite = int(limite or cfg().get("limite_texto", 250))
    texto = (texto or "").strip()
    if _tamanho(texto) <= limite:
        return [texto] if texto else []
    pedacos: list[str] = []
    for par in [x.strip() for x in re.split(r"\n\s*\n", texto) if x.strip()]:
        if _tamanho(par) <= limite:
            pedacos.append(par)
        elif "\n" in par:
            pedacos.extend(_juntar([x for x in par.split("\n") if x.strip()], "\n", limite))
        else:
            pedacos.extend(_cortar(par, limite))
    return _juntar(pedacos, "\n\n", limite)


def canal_do_numero(phone_number_id: Optional[str]) -> Optional[str]:
    """'meta' (número atual, ou evento sem metadata), 'mktzap' (número oficial) ou None (número desconhecido: descartar)."""
    if not phone_number_id or str(phone_number_id) == meta.PHONE_ID:
        return "meta"
    if str(phone_number_id) == str(cfg()["phone_number_id"]):
        return "mktzap"
    return None


def fora_do_teste(numero: Optional[str]) -> bool:
    """04/12/2026 (clínica): enquanto o MarketZap está em TESTE, a Celeste só atende no número oficial os números de
    `mktzap.somente_numeros`. Lista vazia = sem trava (produção). 07/12/2026: vale também para TODO template que sai pelo
    MarketZap (esteira, retorno, lembrete, consulta), não só para as respostas."""
    so = {str(x) for x in (cfg().get("somente_numeros") or [])}
    if not so:
        return False
    return not (set(telefones.variantes(str(numero or ""))) & so)


def para_conversa(conv: Optional[dict], padrao=None):
    """Canal de uma conversa já existente."""
    if (conv or {}).get("canal") == "mktzap":
        return CanalMktZap(conv)
    return padrao or meta.Meta()


def para_envio(nome_canal: Optional[str], conv: Optional[dict] = None):
    """Canal dos jobs de template (`disparos.canal`)."""
    return CanalMktZap(conv) if nome_canal == "mktzap" else meta.Meta()


def _contact_id_da_resposta(resp: Any) -> Optional[str]:
    """O send-hsm devolve {"history_id": {"success": true, "contact_id": "..."}}; só serve se for o id interno (não o telefone)."""
    if not isinstance(resp, dict):
        return None
    hid = resp.get("history_id")
    valor = (hid.get("contact_id") if isinstance(hid, dict) else None) or resp.get("contact_id")
    return str(valor) if valor and not str(valor).isdigit() else None


class CanalMktZap:
    nome = "mktzap"

    def __init__(self, conv: Optional[dict] = None, mz: Optional[MktZap] = None, leitor_meta: Optional[meta.Meta] = None,
                 dormir: Callable[[float], None] = time.sleep, mover_setor: bool = True):
        self.conv = conv or {}
        self.mover_setor = mover_setor               # False no envio de teste: o usuário quer ser avisado antes de mudar setor
        self.mz = mz or MktZap()
        self._meta = leitor_meta
        self.dormir = dormir
        self.atendimento: Optional[dict] = None
        self.setor_anterior: Optional[int] = None    # quando o template caiu em outro setor e foi movido
        self.operador_removido: Optional[int] = None  # atendente que estava no atendimento antes do template da Celeste
        self._hsm: Optional[dict[str, int]] = None
        self.nome_contato: Optional[str] = None      # 08/12/2026: nome do lead quando o job envia sem conversa (o send-hsm recusa sem `name`)

    # ----------------------------------------------------------- apoio
    def meta(self) -> meta.Meta:
        self._meta = self._meta or meta.Meta(phone_id=str(cfg()["phone_number_id"]))
        return self._meta

    def _telefones(self, para: str) -> set[str]:
        nums = set(telefones.variantes(para))
        for campo in ("contato", "wa_id"):
            if self.conv.get(campo):
                nums.update(telefones.variantes(self.conv[campo]))
        return nums

    @staticmethod
    def _novo_id() -> str:
        return f"mktzap-{uuid.uuid4().hex}"   # a API não devolve o wamid do que envia

    def localizar_atendimento(self, telefone: str, contact_id: Optional[str] = None, tentativas: int = 1) -> Optional[dict]:
        """Atendimento ABERTO do lead no canal oficial: pelo contact_id (rápido) ou pelos atualizados nos últimos minutos."""
        c = cfg()
        for i in range(tentativas):
            cid = contact_id or self.conv.get("mktzap_contact_id")
            h = atendimento_aberto(self.mz.atendimentos(contact_id=cid), c["canal_id"]) if cid else None
            if h is None:
                lista = self.mz.atendimentos(atualizados_desde=desde_minutos(float(c.get("procurar_atendimento_minutos") or 30)))
                h = atendimento_aberto(lista, c["canal_id"], self._telefones(telefone))
            if h is not None:
                self.atendimento = h
                return h
            if i < tentativas - 1:
                self.dormir(2.0 * (i + 1))   # o atendimento do template pode levar alguns segundos para aparecer
        return None

    def campos_conversa(self) -> dict:
        """Campos gravados na conversa da Celeste (canal + identificação do atendimento no MarketZap)."""
        h = self.atendimento or {}
        campos = {"canal": "mktzap", "mktzap_history_id": h.get("id"), "mktzap_protocolo": h.get("protocol"),
                  "mktzap_contact_id": h.get("contact_id"), "mktzap_setor_id": h.get("sector_id")}
        if self.setor_anterior is not None:
            campos["mktzap_setor_movido_de"] = self.setor_anterior
        if self.operador_removido is not None:
            campos["mktzap_operador_removido"] = self.operador_removido
        return {k: v for k, v in campos.items() if v is not None}

    def confirmar_atendimento(self, telefone: str) -> tuple[bool, str]:
        """Antes de responder: o atendimento precisa estar aberto e no setor da Celeste."""
        h = self.localizar_atendimento(telefone)
        if h is None:
            return False, "sem atendimento aberto no MarketZap"
        if int(h.get("sector_id") or 0) != int(cfg()["setor_celeste_id"]):
            return False, f"atendimento no setor {h.get('sector_id')}, fora do setor da Celeste"
        return True, ""

    def garantir_setor_celeste(self) -> None:
        h = self.atendimento
        alvo = int(cfg()["setor_celeste_id"])
        protegidos = {int(x) for x in (cfg().get("setores_protegidos") or [])}
        if h and int(h.get("sector_id") or 0) in protegidos:
            # 08/12/2026 (clínica): atendimento na caixa dos Médicos ou da Gerência nunca vem para a Celeste (nem por template,
            # nem quando o lead volta a escrever); a falha deixa o lead para depois, sem mexer no atendimento
            raise MktZapErro(f"atendimento {h.get('protocol')} está no setor {h.get('sector_id')} (protegido): não movido para a Celeste")
        if h and int(h.get("sector_id") or 0) != alvo:
            if not self.mover_setor:
                log.warning("atendimento %s está no setor %s (não movido: mover_setor=False)", h.get("protocol"), h.get("sector_id"))
                return
            anterior = h.get("sector_id")
            self.mz.mudar_setor(h["protocol"], alvo)
            self.setor_anterior = anterior
            log.warning("atendimento %s estava no setor %s; movido para o setor da Celeste", h.get("protocol"), self.setor_anterior)
            h["sector_id"] = alvo

    def liberar_operador(self) -> None:
        """Atendimento no setor da Celeste ainda com uma atendente: tira a atendente (decisão do usuário, 25/11/2026). Sempre DEPOIS
        de mover para o setor da Celeste, que não tem pessoas: assim a distribuição do MarketZap não entrega o lead a ninguém.
        09/12/2026 (clínica): com `mktzap.celeste_responsavel`, a Celeste fica como Responsável do atendimento no lugar de ninguém."""
        h = self.atendimento
        if not h or not self.mover_setor:
            return
        if int(h.get("sector_id") or 0) != int(cfg()["setor_celeste_id"]):
            return
        celeste = usuario_celeste()
        atual = h.get("operator_assigned_id")
        if celeste and responsavel_ativo():
            if atual and int(atual) == celeste:
                return
            self.mz.transferir_operador(h["protocol"], celeste, celeste)
            if atual:
                self.operador_removido = atual
                log.warning("atendimento %s estava com o operador %s; passou para a Celeste", h.get("protocol"), atual)
            h["operator_assigned_id"] = celeste
            return
        if not atual:
            return
        self.mz.tirar_do_automatico(h["protocol"])
        self.operador_removido = atual
        log.warning("atendimento %s estava com o operador %s; liberado para a Celeste", h.get("protocol"), self.operador_removido)
        h["operator_assigned_id"] = None

    def assumir_responsavel(self) -> None:
        """09/12/2026: atendimento no setor da Celeste SEM responsável ganha a Celeste como Responsável. Nunca tira uma pessoa."""
        h = self.atendimento
        celeste = usuario_celeste()
        if not h or not self.mover_setor or not celeste or not responsavel_ativo() or h.get("operator_assigned_id"):
            return
        if int(h.get("sector_id") or 0) != int(cfg()["setor_celeste_id"]):
            return
        self.mz.transferir_operador(h["protocol"], celeste, celeste)
        h["operator_assigned_id"] = celeste

    def trazer_para_celeste(self) -> bool:
        """Atendimento aberto que está em outro setor vem para o da Celeste, sem operador (03/12/2026: só conversa de TESTE que
        começou com o número de teste escrevendo "do nada"). Devolve se o atendimento ficou no setor da Celeste."""
        if not self.atendimento:
            return False
        self.garantir_setor_celeste()
        self.liberar_operador()
        self.assumir_responsavel()
        return int(self.atendimento.get("sector_id") or 0) == int(cfg()["setor_celeste_id"])

    def passar_para_equipe(self, telefone: str, motivo: Optional[str] = None) -> dict:
        """Lead encaminhado: vai para o setor do motivo (`mktzap.setor_por_motivo`, 09/12/2026) ou o de passagem, e sai do modo
        automático (entra na distribuição da equipe)."""
        h = self.atendimento or self.localizar_atendimento(telefone)
        if h is None:
            raise MktZapErro("sem atendimento aberto para transferir")
        setor = setor_da_passagem(motivo)
        conferido: Optional[bool] = None
        for tentativa in range(3):
            # 14/12/2026 (clínica): SEMPRE tirar a Celeste de responsável ao mandar para outra caixinha. Sai antes de mudar o setor
            # e de novo depois: com ela de responsável, o atendimento volta para a caixinha dela.
            try:
                self.mz.tirar_do_automatico(h["protocol"])
            except MktZapErro as e:
                log.warning("transfer-no-operator (antes do setor) %s: %s", h.get("protocol"), e)
            self.mz.mudar_setor(h["protocol"], setor)
            h["sector_id"] = setor
            try:
                self.mz.tirar_do_automatico(h["protocol"])
            except MktZapErro as e:   # atendimento que não estava em modo automático: o setor já mudou, segue
                log.warning("transfer-no-operator %s: %s", h.get("protocol"), e)
            conferido = self._passagem_no_lugar(h, setor)
            if conferido is not False:
                break
            log.warning("passagem %s não ficou no setor %s sem a Celeste (tentativa %s)", h.get("protocol"), setor, tentativa + 1)
        return {"protocolo": h["protocol"], "setor": setor, "conferido": conferido}

    def _passagem_no_lugar(self, h: dict, setor: int) -> Optional[bool]:
        """14/12/2026 (clínica; finais 1482, 4941 e 0580): o MarketZap respondia "sucesso" e o atendimento continuava (ou voltava)
        na caixinha da Celeste. Relê o atendimento alguns segundos depois: True = no setor da equipe e sem a Celeste de responsável;
        False = não ficou; None = não deu para reler (a conferência periódica de jobs/passagens.py pega depois)."""
        try:
            self.dormir(3.0)
            atual = next((a for a in self.mz.atendimentos(contact_id=h.get("contact_id")) if a.get("id") == h.get("id")), None) if h.get("contact_id") else None
        except Exception as e:   # noqa: BLE001
            log.warning("passagem %s: não foi possível reler o atendimento (%s)", h.get("protocol"), str(e)[:120])
            return None
        if atual is None:
            return None
        celeste = usuario_celeste()
        return int(atual.get("sector_id") or 0) == int(setor) and not (celeste and int(atual.get("operator_assigned_id") or 0) == celeste)

    def finalizar(self, telefone: str, status_id: int, usuario_id: int) -> dict:
        """Lead que disse que não quer (08/12/2026, clínica): fecha o atendimento, se ele está aberto e no setor da Celeste.
        Atendimento que já está com a equipe (outro setor ou com atendente) não é fechado pela Celeste."""
        h = self.atendimento or self.localizar_atendimento(telefone)
        if h is None:
            raise MktZapErro("sem atendimento aberto para finalizar")
        operador = h.get("operator_assigned_id")
        if int(h.get("sector_id") or 0) != int(cfg()["setor_celeste_id"]) or (operador and int(operador) != usuario_celeste()):
            raise MktZapErro(f"atendimento no setor {h.get('sector_id')} (atendente {h.get('operator_assigned_id')}): não é da Celeste, não finalizado")
        self.mz.finalizar_atendimento(h["protocol"], status_id, usuario_id)
        return {"protocolo": h["protocol"], "status_id": int(status_id)}

    def _history_id(self, para: str) -> int:
        if self.atendimento:
            return self.atendimento["id"]
        if self.conv.get("mktzap_history_id"):
            return self.conv["mktzap_history_id"]
        h = self.localizar_atendimento(para)
        if h is None:
            raise MktZapErro("sem atendimento aberto no MarketZap para responder")
        return h["id"]

    # ----------------------------------------------------------- mesma interface de meta.Meta
    def enviar_texto(self, para: str, texto: str) -> str:
        """Texto acima do limite do MarketZap sai em mensagens seguidas (o orquestrador grava o texto inteiro com um id só)."""
        history_id = self._history_id(para)
        for i, pedaco in enumerate(dividir_texto(texto)):
            if i:
                self.dormir(1.0)   # mantém a ordem e dá o ritmo de quem digita
            self.mz.enviar_texto(history_id, pedaco)
        return self._novo_id()

    def enviar_imagem_link(self, para: str, url: str, legenda: str = "") -> str:
        self.mz.enviar_midia(self._history_id(para), "image", url, legenda)
        return self._novo_id()

    def enviar_video_link(self, para: str, url: str, legenda: str = "") -> str:
        """'mktzap' (03/12/2026: o MarketZap liberou media.type "video" no send-message-waent) manda o vídeo de verdade, pelo
        MarketZap; 'link' manda o link em texto; 'meta' manda o vídeo pela Meta (sem permissão no número oficial)."""
        modo = cfg().get("video")
        if modo == "meta":
            return self.meta().enviar_video_link(para, url, legenda)
        if modo == "mktzap":
            self.mz.enviar_midia(self._history_id(para), "video", url, legenda)
            return self._novo_id()
        return self.enviar_texto(para, f"{legenda}\n\n{url}" if legenda else url)

    def enviar_video(self, para: str, media_id: str, legenda: str = "") -> str:
        raise MktZapErro("vídeo por media_id não existe no MarketZap; use enviar_video_link")

    def enviar_botao_url(self, para: str, texto: str, rotulo: str, url: str) -> str:
        return self.enviar_texto(para, f"{texto}\n\n{url}")

    def enviar_botoes_resposta(self, para: str, texto: str, botoes: list[tuple[str, str]]) -> str:
        return self.enviar_texto(para, texto)

    def marcar_lida(self, wamid: str) -> None:
        """Desligado (25/11/2026): a Meta recusa "lida" do app da Celeste no número oficial (code 10, subcode 2593181)."""
        return None

    def mostrar_digitando(self, wamid: str) -> None:
        """Sem efeito no número oficial: é a mesma chamada do "lida", que a Meta recusa para o app da Celeste."""
        return None

    def baixar_midia(self, media_id: str) -> tuple[bytes, str]:
        return self.meta().baixar_midia(media_id)

    def _mapa_hsm(self) -> dict[str, int]:
        if self._hsm is None:
            self._hsm = {}
            for t in self.mz.templates_hsm():
                for chave in (t.get("element_name"), t.get("name")):
                    if chave:
                        self._hsm.setdefault(str(chave), int(t["id"]))
        return self._hsm

    def texto_do_template(self, nome: str, parametros: list[str]) -> Optional[str]:
        """Corpo do template como o MarketZap guarda ({{n}} preenchidos), com marca da imagem do cabeçalho quando houver."""
        alvo = self.nome_no_mktzap(nome)
        for t in self.mz.templates_hsm():
            if alvo in (t.get("element_name"), t.get("name")):
                corpo = str(t.get("template") or "")
                if corpo.startswith('"') and corpo.endswith('"'):
                    import json
                    try:
                        corpo = json.loads(corpo)
                    except ValueError:
                        pass
                for i, p in enumerate(parametros, 1):
                    corpo = corpo.replace("{{%d}}" % i, p)
                marca = f"[imagem do template {alvo}]\n" if t.get("header_type") == "image" else ""
                return marca + corpo
        return None

    def nome_no_mktzap(self, nome: str) -> str:
        return (cfg().get("templates") or {}).get(nome) or nome

    def templates(self) -> list[dict]:
        """No formato da Meta (name/status), para a checagem de aprovados dos jobs."""
        mapa = self._mapa_hsm()
        return [{"name": n, "status": "APPROVED", "hsm_id": i} for n, i in mapa.items()] + \
               [{"name": orig, "status": "APPROVED", "hsm_id": mapa[dest]} for orig, dest in (cfg().get("templates") or {}).items() if dest in mapa]

    def enviar_template(self, para: str, nome: str, parametros_corpo: list[str], idioma: str = "pt_BR",
                        imagem_cabecalho: Optional[str] = None) -> str:
        self.atendimento, self.setor_anterior, self.operador_removido = None, None, None   # os jobs usam a mesma instância para vários leads
        if fora_do_teste(para):   # trava de teste: nenhum template sai pelo número oficial para quem não está na lista
            raise MktZapErro("número fora do teste do MarketZap (mktzap.somente_numeros): template não enviado")
        if imagem_cabecalho:
            log.warning("template %s com imagem no cabeçalho: a API do MarketZap não documenta como enviar a imagem (pergunta ao suporte)", nome)
        hsm_id = self._mapa_hsm().get(self.nome_no_mktzap(nome))
        if hsm_id is None:
            raise MktZapErro(f"template {self.nome_no_mktzap(nome)} não existe no MarketZap")
        # 08/12/2026: sem `name` o MarketZap devolve HTTP 400 "Payload inválido" (rodada das 11h20: 14 templates recusados; o ensaio
        # de 07/12 passou porque mandava o nome). Os jobs que enviam sem conversa preenchem `nome_contato` com o nome do lead
        resp = self.mz.enviar_hsm(para, hsm_id, parametros_corpo, nome=self.conv.get("nome") or self.nome_contato or str(para),
                                  setor_id=cfg()["setor_celeste_id"], automatico=bool(cfg().get("atendimento_automatico", True)))
        h = self.localizar_atendimento(para, contact_id=_contact_id_da_resposta(resp), tentativas=3)
        if h is None:
            log.error("template %s enviado pelo MarketZap, mas o atendimento não foi localizado (setor não conferido)", nome)
        else:
            self.garantir_setor_celeste()
            self.liberar_operador()
            self.assumir_responsavel()
        return self._novo_id()
