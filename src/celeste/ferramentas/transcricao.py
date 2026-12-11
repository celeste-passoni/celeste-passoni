# -*- coding: utf-8 -*-
"""Transcrição de áudio (Google Speech-to-Text v2, pt-BR) e consulta de CEP (ViaCEP)."""
from __future__ import annotations

import logging
import os
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

import requests

from celeste.comum import config

log = logging.getLogger(__name__)


# ----------------------------------------------------------------- áudio longo (08/12/2026)
# O reconhecimento síncrono do Speech-to-Text só aceita até 60 s. Caso real: áudio de 80 s ficou sem transcrição e a Celeste pediu
# para a lead escrever. O áudio do WhatsApp é OGG/Opus: dá para cortar nas fronteiras de página, sem decodificar, repetindo os
# cabeçalhos em cada parte. Cada parte é transcrita em separado e os textos são juntados na ordem.
LIMITE_SINCRONO_S = 55.0     # acima disto o áudio é cortado (o limite do serviço é 60 s)
PARTE_S = 50.0               # tamanho de cada parte
MAX_PARTES = 12              # ~10 min; acima disto não transcreve (a Celeste pede por texto)
_TAXA_OPUS = 48000           # a posição (granule) do OGG/Opus é sempre contada em 48 kHz


def _tabela_crc() -> list[int]:
    t = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if r & 0x80000000 else (r << 1) & 0xFFFFFFFF
        t.append(r)
    return t


_CRC = _tabela_crc()


def crc_ogg(b: bytes) -> int:
    """CRC das páginas OGG (polinômio 0x04C11DB7, sem inversão, início 0)."""
    c = 0
    for x in b:
        c = ((c << 8) & 0xFFFFFFFF) ^ _CRC[((c >> 24) & 0xFF) ^ x]
    return c


def paginas_ogg(b: bytes) -> list[bytes]:
    """Páginas de um arquivo OGG, na ordem. Para na primeira posição que não for uma página inteira."""
    saida, i = [], 0
    while i + 27 <= len(b) and b[i:i + 4] == b"OggS":
        nseg = b[i + 26]
        tam = 27 + nseg + sum(b[i + 27:i + 27 + nseg])
        if i + tam > len(b):
            break
        saida.append(b[i:i + tam])
        i += tam
    return saida


def _granulo(pagina: bytes) -> int:
    return struct.unpack("<q", pagina[6:14])[0]


def duracao_ogg(b: bytes) -> float:
    """Duração em segundos de um OGG/Opus (pela posição da última página). 0.0 se não for OGG."""
    ps = paginas_ogg(b)
    return max((_granulo(p) for p in ps), default=0) / _TAXA_OPUS if ps else 0.0


def _refazer_pagina(pagina: bytes, seq: int, granulo: int, tipo: int) -> bytes:
    p = bytearray(pagina)
    p[5] = tipo
    p[6:14] = struct.pack("<q", granulo)
    p[18:22] = struct.pack("<I", seq)
    p[22:26] = b"\0\0\0\0"
    p[22:26] = struct.pack("<I", crc_ogg(bytes(p)))
    return bytes(p)


def partes_ogg(b: bytes, segundos: float = PARTE_S) -> list[bytes]:
    """Corta um OGG/Opus em partes de até `segundos`, cada uma um arquivo OGG válido (cabeçalhos repetidos, páginas renumeradas,
    posição recomeçando do zero, CRC refeito). Se não der para cortar (não é OGG, sem páginas de áudio), devolve o áudio inteiro."""
    ps = paginas_ogg(b)
    n_cab = 0
    while n_cab < len(ps) and _granulo(ps[n_cab]) <= 0:   # OpusHead e OpusTags têm posição 0
        n_cab += 1
    cab, dados = ps[:n_cab], ps[n_cab:]
    if not cab or not dados:
        return [b]
    limite = int(segundos * _TAXA_OPUS)
    grupos, atual, base, ultimo = [], [], 0, 0
    for p in dados:
        g = _granulo(p)
        if atual and g >= 0 and g - base > limite:
            grupos.append((atual, base))
            atual, base = [], ultimo
        atual.append(p)
        if g >= 0:
            ultimo = g
    grupos.append((atual, base))
    saida = []
    for grupo, base in grupos:
        out = [_refazer_pagina(c, i, 0, 0x02 if i == 0 else 0x00) for i, c in enumerate(cab)]
        for n, p in enumerate(grupo):
            g = _granulo(p)
            tipo = (p[5] & 0x01 if n else 0) | (0x04 if n == len(grupo) - 1 else 0)
            out.append(_refazer_pagina(p, len(cab) + n, g - base if g >= 0 else g, tipo))
        saida.append(b"".join(out))
    return saida


def _converter_para_ogg(audio: bytes) -> bytes:
    """Converte qualquer áudio (mp4/m4a/aac/mp3...) para OGG/Opus mono com o ffmpeg do pacote imageio-ffmpeg.
    Arquivo temporário na entrada porque o mp4 do iPhone guarda o índice no fim (não dá para ler pelo stdin)."""
    import imageio_ffmpeg
    with tempfile.TemporaryDirectory() as d:
        ent, sai = os.path.join(d, "entrada.bin"), os.path.join(d, "saida.ogg")
        with open(ent, "wb") as f:
            f.write(audio)
        r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-y", "-i", ent, "-vn",
                            "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", sai], capture_output=True, timeout=90)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg {r.returncode}: {r.stderr[:200]!r}")
        with open(sai, "rb") as f:
            return f.read()


def para_ogg(audio: bytes) -> bytes:
    """11/12/2026 (caso Claudinha): pelo MarketZap, áudio do iPhone chega em audio/mp4 e o corte em partes só funciona com OGG;
    o áudio de 72 s foi inteiro e o serviço recusou ("maximum of 60 seconds"). Tudo que não é OGG é convertido antes.
    Se a conversão falhar, segue com o original (áudio curto ainda é transcrito pelo detector de formato do serviço)."""
    if paginas_ogg(audio):
        return audio
    try:
        return _converter_para_ogg(audio)
    except Exception as e:   # noqa: BLE001
        log.warning("transcrição: conversão para OGG falhou: %s", e)
        return audio


def _reconhecer(audio: bytes) -> str:
    """Uma chamada síncrona ao Speech-to-Text (até 60 s de áudio)."""
    from google.cloud import speech_v2 as speech
    cliente = speech.SpeechClient()
    cfg = speech.RecognitionConfig(auto_decoding_config=speech.AutoDetectDecodingConfig(),
                                   language_codes=["pt-BR"], model="latest_long")
    req = speech.RecognizeRequest(recognizer=f"projects/{config.PROJETO_GCP}/locations/global/recognizers/_",
                                  config=cfg, content=audio)
    resp = cliente.recognize(request=req)
    return " ".join(r.alternatives[0].transcript for r in resp.results if r.alternatives).strip()


def transcrever(audio: bytes, mime: str = "audio/ogg") -> str:
    """Transcreve um áudio do WhatsApp (OGG/Opus). Retorna '' se falhar — a IA pede por texto.
    08/12/2026: áudio com mais de 55 s é cortado em partes de 50 s, transcritas em paralelo e juntadas na ordem. Se uma parte
    falhar, o resultado é '' (meia transcrição faria a Celeste responder só a metade do que o lead disse)."""
    try:
        audio = para_ogg(audio)
        partes = partes_ogg(audio) if duracao_ogg(audio) > LIMITE_SINCRONO_S else [audio]
        if len(partes) == 1:
            return _reconhecer(audio)
        if len(partes) > MAX_PARTES:
            log.warning("transcrição: áudio de %.0f s (%d partes) acima do máximo; não transcrito", duracao_ogg(audio), len(partes))
            return ""
        with ThreadPoolExecutor(max_workers=4) as pool:
            textos = list(pool.map(_reconhecer, partes))
        log.info("transcrição: áudio de %.0f s em %d partes", duracao_ogg(audio), len(partes))
        return " ".join(t for t in textos if t).strip()
    except Exception as e:  # nunca derruba a conversa
        log.warning("transcrição falhou: %s", e)
        return ""


def viacep(cep: str) -> dict:
    """Faz o que a tela do TI Saúde faz ao digitar o CEP: preenche rua, bairro, cidade e UF. {} se inválido."""
    digitos = "".join(ch for ch in cep if ch.isdigit())
    if len(digitos) != 8:
        return {}
    try:
        d = requests.get(f"https://viacep.com.br/ws/{digitos}/json/", timeout=15).json()
    except Exception:
        return {}
    if d.get("erro"):
        return {}
    return {"endereco": (d.get("logradouro") or "").upper(), "bairro": (d.get("bairro") or "").upper(),
            "cidade": (d.get("localidade") or "").upper(), "uf": d.get("uf", "")}
