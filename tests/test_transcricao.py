# -*- coding: utf-8 -*-
"""Áudio longo (08/12/2026): o Speech-to-Text síncrono só aceita 60 s; o OGG/Opus é cortado em partes e os textos são juntados."""
import struct

from celeste.ferramentas import transcricao as t


def _pagina(seq: int, granulo: int, dados: bytes, tipo: int = 0) -> bytes:
    segs = [255] * (len(dados) // 255) + [len(dados) % 255]
    p = bytearray(b"OggS" + bytes([0, tipo]) + struct.pack("<q", granulo) + struct.pack("<I", 7) + struct.pack("<I", seq)
                  + b"\0\0\0\0" + bytes([len(segs)]) + bytes(segs) + dados)
    p[22:26] = struct.pack("<I", t.crc_ogg(bytes(p)))
    return bytes(p)


def _ogg(segundos: int) -> bytes:
    """Um OGG/Opus de mentira: 2 páginas de cabeçalho e uma página de áudio por segundo."""
    ps = [_pagina(0, 0, b"OpusHead" + b"\x01\x01\x38\x01\x80\xbb\0\0\0\0\0", 0x02), _pagina(1, 0, b"OpusTags" + b"\0" * 8)]
    for s in range(1, segundos + 1):
        ps.append(_pagina(s + 1, s * 48000, bytes([s % 251]) * 300, 0x04 if s == segundos else 0))
    return b"".join(ps)


def _crc_ok(pagina: bytes) -> bool:
    z = bytearray(pagina)
    z[22:26] = b"\0\0\0\0"
    return struct.unpack("<I", pagina[22:26])[0] == t.crc_ogg(bytes(z))


def _dados(pagina: bytes) -> bytes:
    return pagina[27 + pagina[26]:]


def test_crc_ogg_bate_com_o_valor_conhecido():
    # CRC-32 de polinômio 0x04C11DB7, sem inversão e início 0: "123456789" → 0x89A1897F (o cksum, 0x765E7680, é este valor invertido)
    assert t.crc_ogg(b"123456789") == 0x89A1897F


def test_duracao_e_paginas_do_ogg():
    b = _ogg(80)
    assert len(t.paginas_ogg(b)) == 82
    assert t.duracao_ogg(b) == 80.0
    assert t.duracao_ogg(b"ID3\x03 nao e ogg") == 0.0
    assert t.paginas_ogg(b[:-10])[-1] == t.paginas_ogg(b)[-2]      # página cortada no fim do arquivo fica de fora


def test_partes_do_ogg_sao_arquivos_validos_e_juntas_tem_todo_o_audio():
    b = _ogg(130)
    partes = t.partes_ogg(b, 50)
    assert len(partes) == 3
    original = [_dados(p) for p in t.paginas_ogg(b)[2:]]
    juntas = []
    for parte in partes:
        ps = t.paginas_ogg(parte)
        assert all(_crc_ok(p) for p in ps)
        assert _dados(ps[0]).startswith(b"OpusHead") and _dados(ps[1]).startswith(b"OpusTags")
        assert ps[0][5] == 0x02 and ps[-1][5] & 0x04                 # começa com a marca de início e termina com a de fim
        assert [struct.unpack("<I", p[18:22])[0] for p in ps] == list(range(len(ps)))   # páginas renumeradas
        assert 0 < t.duracao_ogg(parte) <= 50
        assert struct.unpack("<q", ps[2][6:14])[0] == 48000          # a posição recomeça do zero em cada parte
        juntas += [_dados(p) for p in ps[2:]]
    assert juntas == original
    assert [round(t.duracao_ogg(p)) for p in partes] == [50, 50, 30]


def test_o_que_nao_da_para_cortar_volta_inteiro():
    assert t.partes_ogg(b"qualquer coisa") == [b"qualquer coisa"]
    so_cabecalho = _ogg(0)
    assert t.partes_ogg(so_cabecalho) == [so_cabecalho]


def test_audio_curto_vai_inteiro_em_uma_chamada(monkeypatch):
    vistos = []
    monkeypatch.setattr(t, "_reconhecer", lambda a: vistos.append(a) or "oi, tudo bem?")
    b = _ogg(47)
    assert t.transcrever(b, "audio/ogg; codecs=opus") == "oi, tudo bem?"
    assert vistos == [b]
    assert t.transcrever(b"audio em outro formato", "audio/mpeg") == "oi, tudo bem?"   # sem OGG não há corte


def test_audio_de_80_segundos_e_transcrito_em_partes_e_na_ordem(monkeypatch):
    # caso real de 08/12/2026: áudio de 80 s deu "Audio can be of a maximum of 60 seconds" e a Celeste pediu para a lead escrever
    b = _ogg(80)
    partes = t.partes_ogg(b)
    textos = {partes[0]: "qual o valor da consulta", partes[1]: "pode passar pelo WhatsApp?"}
    monkeypatch.setattr(t, "_reconhecer", lambda a: textos[a])
    assert len(partes) == 2 and all(t.duracao_ogg(p) <= 50 for p in partes)
    assert t.transcrever(b) == "qual o valor da consulta pode passar pelo WhatsApp?"


def test_parte_que_falha_deixa_o_audio_sem_transcricao(monkeypatch):
    b = _ogg(80)
    segunda = t.partes_ogg(b)[1]

    def reconhecer(a):
        if a == segunda:
            raise RuntimeError("503")
        return "primeira metade"
    monkeypatch.setattr(t, "_reconhecer", reconhecer)
    assert t.transcrever(b) == ""          # meia transcrição faria a Celeste responder só a metade


def test_audio_longo_demais_nao_e_transcrito(monkeypatch):
    chamadas = []
    monkeypatch.setattr(t, "_reconhecer", lambda a: chamadas.append(1) or "x")
    assert t.transcrever(_ogg(50 * t.MAX_PARTES + 30)) == ""
    assert chamadas == []


def test_audio_mp4_longo_e_convertido_para_ogg_e_cortado(monkeypatch):
    """11/12/2026 (caso Claudinha): áudio do iPhone (audio/mp4) de 72 s ia inteiro e o serviço recusava (máximo 60 s)."""
    mp4 = b"\0\0\0\x20ftypM4A " + b"x" * 100
    convertidos = []
    monkeypatch.setattr(t, "_converter_para_ogg", lambda a: convertidos.append(a) or _ogg(80))
    vistos = []
    monkeypatch.setattr(t, "_reconhecer", lambda a: vistos.append(a) or "trecho")
    assert t.transcrever(mp4, "audio/mp4") == "trecho trecho"
    assert convertidos == [mp4] and len(vistos) == 2 and all(v.startswith(b"OggS") for v in vistos)


def test_ogg_nao_passa_pela_conversao(monkeypatch):
    monkeypatch.setattr(t, "_converter_para_ogg", lambda a: (_ for _ in ()).throw(AssertionError("não devia converter")))
    monkeypatch.setattr(t, "_reconhecer", lambda a: "oi")
    assert t.transcrever(_ogg(10)) == "oi"


def test_conversao_que_falha_segue_com_o_original(monkeypatch):
    mp4 = b"\0\0\0\x20ftypM4A curto"
    def falha(a):
        raise RuntimeError("ffmpeg 1")
    monkeypatch.setattr(t, "_converter_para_ogg", falha)
    vistos = []
    monkeypatch.setattr(t, "_reconhecer", lambda a: vistos.append(a) or "oi")
    assert t.transcrever(mp4, "audio/mp4") == "oi" and vistos == [mp4]


def test_conversao_de_verdade_com_ffmpeg():
    """Sem rede: gera 70 s de silêncio em m4a com o próprio ffmpeg e confere que vira OGG de ~70 s em 2 partes."""
    import os, subprocess, tempfile
    import imageio_ffmpeg
    with tempfile.TemporaryDirectory() as d:
        m4a = os.path.join(d, "a.m4a")
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "anullsrc=r=44100:cl=mono", "-t", "70", "-c:a", "aac", m4a], check=True, timeout=60)
        audio = open(m4a, "rb").read()
    ogg = t.para_ogg(audio)
    assert ogg.startswith(b"OggS") and 69 < t.duracao_ogg(ogg) < 71 and len(t.partes_ogg(ogg)) == 2
