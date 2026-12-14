# -*- coding: utf-8 -*-
"""Gravação de uma mensagem recebida do lead na conversa (usada pelo gateway e, para o lead novo, pelo orquestrador)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from google.cloud import firestore

PREVIAS = {"audio": "🎤 áudio", "voice": "🎤 áudio", "image": "🖼️ imagem", "document": "📎 documento", "video": "🎬 vídeo", "sticker": "sticker"}


def gravar_mensagem(conv_ref, ev: dict) -> bool:
    """Grava a mensagem e atualiza a conversa (última mensagem, janela de 24 h, pendente de resposta). False = já estava gravada
    (a Meta reenvia webhooks)."""
    msg_ref = conv_ref.collection("mensagens").document(ev["wamid"])
    if msg_ref.get().exists:
        return False
    recebido = datetime.fromtimestamp(int(ev["timestamp"]), tz=timezone.utc)
    msg_ref.set({
        "direcao": "lead", "tipo": ev["tipo"], "texto": ev.get("texto"), "botao": ev.get("botao"),
        "media_id": ev.get("media_id"), "mime": ev.get("mime"), "contexto_wamid": ev.get("contexto"),
        "recebido_em": recebido, "gravado_em": firestore.SERVER_TIMESTAMP,
        "transcricao": None, "midia_gcs": None,
    })
    if not (conv_ref.get().to_dict() or {}).get("primeira_msg_lead_em"):
        conv_ref.set({"primeira_msg_lead_em": firestore.SERVER_TIMESTAMP}, merge=True)
    janela = datetime.now(timezone.utc) + timedelta(hours=24)
    if ev["tipo"] == "reaction":
        # 13/11/2026 (caso Andrea): reação com emoji não é mensagem. A última mensagem da conversa e a contagem de lembretes ficam
        # como estavam; o orquestrador decide se a reação pede resposta (só quando reage a uma pergunta).
        conv_ref.set({"ultima_msg_lead_em": firestore.SERVER_TIMESTAMP, "janela_24h_ate": janela, "pendente_resposta": True}, merge=True)
        return True
    previa = ev.get("texto") or ev.get("botao") or PREVIAS.get(ev["tipo"], f"[{ev['tipo']}]")
    conv_ref.set({"ultima": {"texto": str(previa)[:160], "direcao": "lead", "tipo": ev["tipo"], "em": recebido},
                  "ultima_msg_lead_em": firestore.SERVER_TIMESTAMP,
                  "janela_24h_ate": janela,
                  "lembretes_enviados": 0,          # lembretes contam por fio: o lead respondeu, zera
                  "pendente_resposta": True}, merge=True)
    return True
