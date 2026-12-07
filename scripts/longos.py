#!/usr/bin/env python3
"""Vídeos longos de autoajuda do Corte de Mestre: roteiro escrito pela tarefa agendada do Claude, narração com voz
sintética (Gemini, com a voz Microsoft como reserva), frases animadas no HyperFrames e postagem no YouTube.

Comandos:
  pauta          (Claude) prepara .longos/pauta.json: regras, últimos vídeos longos e temas recentes dos cortes
  salvar ARQ     (Claude) valida o roteiro e grava longos/roteiros/AAAA-MM-DD.json
  renderizar     (GitHub Actions) narra, monta e renderiza os roteiros pendentes
  postar         (GitHub Actions) envia ao YouTube (com a miniatura) e abre a issue
  narrar-teste   (local) narra um texto curto com a voz configurada, para conferir
"""
import argparse
import asyncio
import base64
import datetime as dt
import difflib
import json
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import wave
from pathlib import Path

import cortes
import editor_hf
import editor_longo
from cortes import HOJE, RAIZ, TZ, ler_json, log, salvar_json

DIR_ROT = RAIZ / "longos" / "roteiros"
DIR_TMP = RAIZ / ".longos"
DIR_SAIDA = RAIZ / "saida-longos"
TRATAMENTO = ("highpass=f=70,acompressor=threshold=-20dB:ratio=2:attack=20:release=250,"
              "loudnorm=I=-16:TP=-1.5:LRA=7")
PAUSA_TRECHO = 0.75          # silêncio entre os trechos narrados em separado
MAX_PALAVRAS_TRECHO = 330    # cada pedido ao Gemini fica com ~2 a 3 min de áudio


class VozIndisponivel(RuntimeError):
    pass


def cfg_longos(cfg):
    lg = cfg.get("longos") or {}
    lg.setdefault("palavras", [1100, 1900])
    lg.setdefault("blocos", [8, 20])
    lg.setdefault("fps", 25)
    lg.setdefault("qualidade", "delivery")
    lg.setdefault("voz", {})
    return lg


def contar(texto):
    return len(re.findall(r"\w+", texto))


# ───────────────────────────── pauta e roteiro (Claude) ─────────────────────────────

def pauta(cfg):
    lg = cfg_longos(cfg)
    longos = []
    for arq in sorted(DIR_ROT.glob("*.json"))[-30:]:
        r = ler_json(arq, {}) or {}
        longos.append({"data": r.get("data"), "titulo": r.get("titulo"), "capa": r.get("capa"),
                       "capitulos": [b.get("capitulo") for b in r.get("blocos", []) if b.get("capitulo")]})
    temas = []
    for arq in sorted(cortes.DIR_ROT.glob("*.json"))[-7:]:
        r = ler_json(arq, {}) or {}
        temas += [c.get("titulo") for c in r.get("cortes", []) if c.get("titulo")]
    dados = {
        "data": HOJE,
        "canal": cfg["canal"]["nome"],
        "regras": {
            "palavras_total": lg["palavras"], "blocos": lg["blocos"], "palavras_por_bloco": [30, 260],
            "titulo": [20, 90], "capa": [6, 34], "frase": [8, 80], "capitulo": [3, 40],
            "descricao": [150, 2000], "tags": [5, 15],
        },
        "formato": {"titulo": "...", "capa": "texto grande da abertura e da miniatura", "descricao": "...",
                    "tags": ["..."],
                    "blocos": [{"capitulo": "opcional: abre um capítulo", "frase": "frase-chave na tela",
                                "texto": "o que o locutor fala neste bloco"}]},
        "ultimos_longos": longos,
        "temas_recentes_dos_cortes": temas[-21:],
    }
    salvar_json(DIR_TMP / "pauta.json", dados)
    log(f"Pauta em {DIR_TMP / 'pauta.json'}: {len(longos)} vídeo(s) longo(s) anteriores, {len(temas)} corte(s) recentes.")


def salvar(arq, cfg, forcar=False):
    lg = cfg_longos(cfg)
    r = ler_json(arq)
    if not isinstance(r, dict):
        sys.exit("ERRO: o arquivo precisa ser um objeto JSON com titulo, capa, descricao, tags e blocos.")
    erros = []

    def faixa(nome, valor, lim):
        n = len(str(valor or "").strip())
        if not lim[0] <= n <= lim[1]:
            erros.append(f"'{nome}' com {n} caracteres (use {lim[0]} a {lim[1]})")

    faixa("titulo", r.get("titulo"), (20, 90))
    faixa("capa", r.get("capa"), (6, 34))
    faixa("descricao", r.get("descricao"), (150, 2000))
    tit = str(r.get("titulo", ""))
    if "#shorts" in tit.lower():
        erros.append("'titulo' não leva #shorts")
    if tit.isupper():
        erros.append("'titulo' não pode estar todo em maiúsculas")
    tags = r.get("tags", [])
    if not isinstance(tags, list) or not 5 <= len(tags) <= 15:
        erros.append("'tags' precisa de 5 a 15 termos")
    elif sum(len(str(t)) + 2 for t in tags) > 480:
        erros.append("'tags' passam de 480 caracteres somados (limite do YouTube: 500)")
    blocos = r.get("blocos", [])
    if not isinstance(blocos, list) or not lg["blocos"][0] <= len(blocos) <= lg["blocos"][1]:
        erros.append(f"use de {lg['blocos'][0]} a {lg['blocos'][1]} blocos")
        blocos = blocos if isinstance(blocos, list) else []
    limpos, total = [], 0
    for i, b in enumerate(blocos, 1):
        texto = re.sub(r"\s+", " ", str(b.get("texto", ""))).strip()
        frase = re.sub(r"\s+", " ", str(b.get("frase", ""))).strip()
        cap = re.sub(r"\s+", " ", str(b.get("capitulo", "") or "")).strip()
        n = contar(texto)
        total += n
        if not 30 <= n <= 260:
            erros.append(f"bloco {i}: 'texto' com {n} palavras (use 30 a 260)")
        if not 8 <= len(frase) <= 80:
            erros.append(f"bloco {i}: 'frase' com {len(frase)} caracteres (use 8 a 80)")
        if cap and not 3 <= len(cap) <= 40:
            erros.append(f"bloco {i}: 'capitulo' com {len(cap)} caracteres (use 3 a 40)")
        limpos.append({**({"capitulo": cap} if cap else {}), "frase": frase, "texto": texto})
    if not lg["palavras"][0] <= total <= lg["palavras"][1]:
        erros.append(f"narração com {total} palavras (use {lg['palavras'][0]} a {lg['palavras'][1]}, ≈ 8 a 13 min)")
    destino = DIR_ROT / f"{HOJE}.json"
    existente = ler_json(destino, {}) or {}
    if (existente.get("renderizado") or existente.get("youtube_id")) and not forcar:
        erros.append(f"o vídeo longo de {HOJE} já foi renderizado/postado (use --forcar para trocar)")
    if erros:
        for e in erros:
            log(f"ERRO: {e}")
        sys.exit(1)
    rot = {"data": HOJE, "criado": dt.datetime.now(TZ).isoformat(timespec="seconds"),
           "titulo": tit.strip(), "capa": str(r["capa"]).strip(), "descricao": str(r["descricao"]).strip(),
           "tags": [str(t).strip() for t in tags], "palavras": total,
           "minutos_estimados": round(total / 140, 1), "blocos": limpos}
    salvar_json(destino, rot)
    log(f"Roteiro salvo em {destino.relative_to(RAIZ)}: {len(limpos)} blocos, {total} palavras "
        f"(≈ {total / 140:.0f} min).")


# ───────────────────────────── narração ─────────────────────────────

def trechos(blocos):
    """Agrupa blocos seguidos em trechos de até ~330 palavras (um pedido de voz por trecho)."""
    grupos, atual, n = [], [], 0
    for i, b in enumerate(blocos):
        k = contar(b["texto"])
        if atual and n + k > MAX_PALAVRAS_TRECHO:
            grupos.append(atual)
            atual, n = [], 0
        atual.append(i)
        n += k
    if atual:
        grupos.append(atual)
    return grupos


def _pcm_para_wav(pcm, taxa, destino):
    with wave.open(str(destino), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(taxa)
        w.writeframes(pcm)


def _espera_429(corpo):
    """Segundos pedidos pelo Gemini num erro 429, e se a cota esgotada é a do dia."""
    m = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', corpo)
    diaria = bool(re.search(r"PerDay|per day|daily", corpo, re.I))
    return (float(m.group(1)) if m else 30.0), diaria


def gemini_tts(texto, voz, estilo, modelo, chave, destino):
    corpo = {"contents": [{"parts": [{"text": f"{estilo}\n\n{texto}"}]}],
             "generationConfig": {"responseModalities": ["AUDIO"],
                                  "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voz}}}}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
    for tentativa in range(5):
        req = urllib.request.Request(url, data=json.dumps(corpo).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "x-goog-api-key": chave})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                dados = json.loads(r.read())
            parte = dados["candidates"][0]["content"]["parts"][0]["inlineData"]
            taxa = 24000
            for pedaco in str(parte.get("mimeType", "")).split(";"):
                if pedaco.strip().startswith("rate="):
                    taxa = int(pedaco.split("=")[1])
            _pcm_para_wav(base64.b64decode(parte["data"]), taxa, destino)
            return
        except urllib.error.HTTPError as e:
            det = e.read().decode(errors="ignore")
            if e.code == 429:
                espera, diaria = _espera_429(det)
                if diaria or espera > 180 or tentativa == 4:
                    raise VozIndisponivel(f"{modelo}: cota do Gemini esgotada ({det[:160]})") from e
                log(f"    Gemini pediu {espera:.0f}s de espera (limite por minuto)")
                time.sleep(espera + 2)
                continue
            if e.code >= 500 and tentativa < 4:
                time.sleep(10 * (tentativa + 1))
                continue
            raise VozIndisponivel(f"{modelo}: HTTP {e.code} ({det[:200]})") from e
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError) as e:
            if tentativa < 4:
                time.sleep(10)
                continue
            raise VozIndisponivel(f"{modelo}: {e}") from e


async def _edge(texto, voz, vel, tom, destino):
    import edge_tts
    await edge_tts.Communicate(texto, voz, rate=vel, pitch=tom).save(str(destino))


def edge_tts_arq(texto, reserva, destino):
    for tentativa in range(3):
        try:
            asyncio.run(_edge(texto, reserva.get("nome", "pt-BR-AntonioNeural"), reserva.get("velocidade", "-12%"),
                              reserva.get("tom", "-10Hz"), destino))
            if Path(destino).stat().st_size > 1000:
                return
        except Exception as e:  # noqa: BLE001
            log(f"    voz reserva falhou ({e}); tentativa {tentativa + 1}")
            time.sleep(5)
    raise RuntimeError("a voz reserva (Microsoft) também falhou")


def aparar(origem, destino):
    """Tira o silêncio do começo e do fim do trecho (o meio fica como a voz falou)."""
    cortes.rodar(["ffmpeg", "-y", "-v", "error", "-i", str(origem), "-af",
                  "silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.05,areverse,"
                  "silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.12,areverse",
                  "-ac", "1", "-ar", "48000", str(destino)])


class Whisper:
    def __init__(self):
        self.modelo = None
        try:
            from faster_whisper import WhisperModel
            self.modelo = WhisperModel(os.environ.get("WHISPER_MODELO", "small"), device="cpu", compute_type="int8")
        except Exception as e:  # noqa: BLE001
            log(f"  Whisper indisponível ({e}); a legenda segue o ritmo médio da fala.")

    def palavras(self, wav48):
        if not self.modelo:
            return None
        wav16 = Path(wav48).with_suffix(".16k.wav")
        cortes.rodar(["ffmpeg", "-y", "-v", "error", "-i", str(wav48), "-ac", "1", "-ar", "16000", str(wav16)])
        try:
            import numpy as np
            with wave.open(str(wav16), "rb") as w:
                audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
            segs, _ = self.modelo.transcribe(audio, language="pt", word_timestamps=True, vad_filter=False,
                                             beam_size=1, condition_on_previous_text=False)
            return [(w.start, w.end, w.word.strip()) for s in segs for w in (s.words or []) if w.word.strip()]
        except Exception as e:  # noqa: BLE001
            log(f"  Whisper falhou ({e}).")
            return None
        finally:
            wav16.unlink(missing_ok=True)


def _norm(p):
    p = unicodedata.normalize("NFKD", p.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in p if not unicodedata.combining(c)))


def alinhar(roteiro, ouvidas, dur):
    """Tempo de cada palavra do roteiro a partir das palavras que o Whisper ouviu (as que não casam são
    distribuídas entre as vizinhas, pelo tamanho). Sem Whisper, espalha pelo ritmo médio."""
    n = len(roteiro)
    tempos = [None] * n
    if ouvidas:
        a = [_norm(p) for p in roteiro]
        b = [_norm(w) for _, _, w in ouvidas]
        for bl in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
            for k in range(bl.size):
                ini, fim, _ = ouvidas[bl.b + k]
                tempos[bl.a + k] = (float(ini), float(fim))
    ancoras = [(-1, (0.0, 0.0))] + [(i, t) for i, t in enumerate(tempos) if t] + [(n, (dur, dur))]
    for (i0, t0), (i1, t1) in zip(ancoras, ancoras[1:]):
        if i1 - i0 <= 1:
            continue
        meio = roteiro[i0 + 1:i1]
        pesos = [len(p) + 2 for p in meio]
        ini, fim = t0[1], max(t1[0], t0[1])
        passo = (fim - ini) / max(sum(pesos), 1)
        t = ini
        for k, p in enumerate(meio):
            d = pesos[k] * passo
            tempos[i0 + 1 + k] = (t, t + d * 0.92)
            t += d
    return [(round(t[0], 3), round(t[1], 3), roteiro[i]) for i, t in enumerate(tempos)]


def similaridade(roteiro, ouvidas):
    if not ouvidas:
        return 1.0
    a = [_norm(p) for p in roteiro]
    b = [_norm(w) for _, _, w in ouvidas]
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def narrar(rot, cfg, pasta, provedor):
    """Narra o roteiro em trechos e devolve (narracao.wav, duração, palavras com tempo, blocos com início)."""
    lg = cfg_longos(cfg)
    vz = lg["voz"]
    blocos = rot["blocos"]
    grupos = trechos(blocos)
    whisper = Whisper()
    chave = os.environ.get("GEMINI_API_KEY", "").strip()
    modelos = vz.get("gemini_modelos") or ["gemini-2.5-flash-preview-tts"]
    estilo = vz.get("estilo", "").strip()
    voz = vz.get("gemini_voz", "Orus")
    pasta.mkdir(parents=True, exist_ok=True)
    opcoes = [(m, "gemini") for m in modelos] if provedor == "gemini" else [("edge", "edge")]
    ultimo_erro = ""
    for modelo, tipo in opcoes:
        try:
            partes = []
            for n, idx in enumerate(grupos, 1):
                texto = "\n\n".join(blocos[i]["texto"] for i in idx)
                bruto, limpo = pasta / f"bruto{n}", pasta / f"trecho{n}.wav"
                for tentativa in range(3):
                    if tipo == "gemini":
                        log(f"  voz {voz} ({modelo}): trecho {n}/{len(grupos)}, {contar(texto)} palavras")
                        gemini_tts(texto, voz, estilo, modelo, chave, bruto.with_suffix(".wav"))
                        aparar(bruto.with_suffix(".wav"), limpo)
                    else:
                        log(f"  voz reserva {vz.get('reserva', {}).get('nome', 'pt-BR-AntonioNeural')}: "
                            f"trecho {n}/{len(grupos)}")
                        edge_tts_arq(texto, vz.get("reserva", {}), bruto.with_suffix(".mp3"))
                        aparar(bruto.with_suffix(".mp3"), limpo)
                    palavras_txt = texto.split()
                    ouvidas = whisper.palavras(limpo)
                    sim = similaridade(palavras_txt, ouvidas)
                    if sim >= 0.72 or tipo == "edge" or tentativa == 2:
                        break
                    log(f"    a fala saiu diferente do texto (semelhança {sim:.2f}); peço de novo")
                if tipo == "gemini" and sim < 0.6:
                    raise VozIndisponivel(f"{modelo}: a fala não seguiu o texto (semelhança {sim:.2f})")
                d = cortes.duracao(limpo)
                partes.append({"wav": limpo, "dur": d, "idx": idx, "palavras": alinhar(palavras_txt, ouvidas, d)})
                if tipo == "gemini" and n < len(grupos):
                    time.sleep(float(vz.get("intervalo_s", 21)))
            break
        except VozIndisponivel as e:
            ultimo_erro = str(e)
            log(f"  {e}")
            continue
    else:
        raise VozIndisponivel(ultimo_erro or "nenhum modelo de voz respondeu")
    # junta os trechos com uma pausa e aplica o mesmo tratamento de áudio das amostras
    lista, desloc, palavras, inicio_bloco = [], 0.0, [], {}
    silencio = pasta / "pausa.wav"
    cortes.rodar(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                  "-t", f"{PAUSA_TRECHO}", str(silencio)])
    for k, p in enumerate(partes):
        if k:
            lista.append(silencio)
            desloc += PAUSA_TRECHO
        lista.append(p["wav"])
        # início de cada bloco: tempo da primeira palavra dele
        pos = 0
        for i in p["idx"]:
            n_pal = len(blocos[i]["texto"].split())
            inicio_bloco[i] = desloc + max(0.0, p["palavras"][pos][0] - 0.15) if pos < len(p["palavras"]) else desloc
            pos += n_pal
        palavras += [(a + desloc, b + desloc, w) for a, b, w in p["palavras"]]
        desloc += p["dur"]
    txt = pasta / "lista.txt"
    txt.write_text("".join(f"file '{Path(x).resolve()}'\n" for x in lista), encoding="utf-8")
    junto, final = pasta / "junto.wav", pasta / "narracao.wav"
    cortes.rodar(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(txt), "-c", "copy", str(junto)])
    cortes.rodar(["ffmpeg", "-y", "-v", "error", "-i", str(junto), "-af", TRATAMENTO, "-ar", "48000", "-ac", "1",
                  str(final)])
    dur = cortes.duracao(final)
    for f in list(pasta.glob("trecho*")) + list(pasta.glob("bruto*")) + [junto, txt, silencio]:
        Path(f).unlink(missing_ok=True)
    blocos_t = [{**b, "ini": round(inicio_bloco.get(i, 0.0), 3)} for i, b in enumerate(blocos)]
    voz_usada = "reserva" if opcoes[0][1] == "edge" else f"{voz} ({modelo})"
    return final, dur, palavras, blocos_t, voz_usada


# ───────────────────────────── render ─────────────────────────────

def misturar_musica(video, lg, destino):
    arq = lg.get("musica") or ""
    caminho = (RAIZ / arq) if arq and not Path(arq).is_absolute() else Path(arq)
    if not arq or not caminho.is_file():
        return video
    vol = float(lg.get("volume_musica", 0.08))
    dur = cortes.duracao(video)
    cortes.rodar(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-stream_loop", "-1", "-i", str(caminho),
                  "-filter_complex",
                  f"[1:a]volume={vol},afade=t=in:d=3,afade=t=out:st={max(0, dur - 5):.2f}:d=5,atrim=0:{dur:.2f}[m];"
                  f"[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
                  "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                  "-movflags", "+faststart", str(destino)], timeout=3600)
    return destino


def renderizar_um(rot, cfg, pasta):
    lg = cfg_longos(cfg)
    vz = lg["voz"]
    tem_chave = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    provedor = str(vz.get("provedor", "gemini")).lower()
    if provedor == "gemini" and not tem_chave:
        if vz.get("esperar_chave", True) and not rot.get("usar_reserva"):
            raise VozIndisponivel("falta o secret GEMINI_API_KEY: o vídeo espera a chave para sair com a voz Gemini")
        provedor = "edge"
    if rot.get("usar_reserva"):
        provedor = "edge"
    pasta.mkdir(parents=True, exist_ok=True)
    narr, dur, palavras, blocos, voz_usada = narrar(rot, cfg, pasta, provedor)
    log(f"  narração pronta: {dur / 60:.1f} min, voz {voz_usada}")
    fps = int(lg["fps"])
    final = pasta / "video.mp4"
    total = editor_longo.total_video(dur)
    feito_hf = False
    if editor_hf.cli() and cfg.get("edicao", {}).get("editor", "hyperframes") == "hyperframes":
        proj = pasta / "projeto"
        try:
            editor_longo.montar_projeto(proj, rot, cfg, narr, dur, palavras, blocos, fps)
            erros = editor_longo.checar(proj, log)
            if erros:
                raise RuntimeError("check do HyperFrames: " + "; ".join(erros)[:500])
            inicio = time.time()
            editor_longo.renderizar(proj, final, lg["qualidade"], fps)
            log(f"  renderizado no HyperFrames em {(time.time() - inicio) / 60:.0f} min")
            editor_longo.capa(rot, cfg, pasta / "capa.jpg", pasta)
            feito_hf = True
        except Exception as e:  # noqa: BLE001
            log(f"  HyperFrames falhou ({str(e)[-300:]}); uso o editor ffmpeg.")
        finally:
            shutil.rmtree(proj, ignore_errors=True)
    if not feito_hf:
        editor_longo.render_ffmpeg(rot, cfg, narr, dur, palavras, blocos, final, fps)
        cortes.rodar(["ffmpeg", "-y", "-v", "error", "-ss", "3.2", "-i", str(final), "-frames:v", "1",
                      "-vf", "scale=1280:720", "-q:v", "2", str(pasta / "capa.jpg")])
    d_final = cortes.duracao(final)
    if abs(d_final - total) > 1.5:
        raise RuntimeError(f"vídeo saiu com {d_final:.1f}s, esperado {total:.1f}s")
    com_musica = misturar_musica(final, lg, pasta / "video_musica.mp4")
    if com_musica != final:
        Path(com_musica).replace(final)
    cortes.quadros(final, pasta / "quadros", d_final - 12)
    narr.unlink(missing_ok=True)
    return final, d_final, voz_usada, blocos


def descricao_final(rot, cfg):
    tags = [t for t in rot.get("tags", []) if t][:3]
    hashtags = " ".join("#" + re.sub(r"[^\wÀ-ÿ]", "", t.title().replace(" ", "")) for t in tags)
    caps = [b for b in rot.get("blocos", []) if b.get("capitulo")]
    indice = ""
    if caps and all("ini" in b for b in caps):
        linhas = ["00:00 Abertura"] + [f"{cortes.hms(editor_longo.INICIO_NARR + b['ini'])} {b['capitulo']}" for b in caps]
        if len(linhas) >= 3 and cortes.seg(linhas[1].split()[0]) >= 10:
            indice = "\n\nCapítulos:\n" + "\n".join(linhas)
    return (f"{rot['descricao']}{indice}\n\n"
            f"Texto original do {cfg['canal']['nome']} ({cfg['canal']['handle']}), narrado com voz sintética.\n\n"
            f"{hashtags}").strip()


def renderizar(cfg):
    feitos = 0
    for arq in sorted(DIR_ROT.glob("*.json")):
        rot = ler_json(arq, {}) or {}
        pasta = DIR_SAIDA / rot["data"]
        # já no YouTube, ou pronto nesta execução; renderizado numa execução anterior que não chegou a postar
        # (a pasta de saída some a cada checkout) volta a ser feito
        if rot.get("youtube_id") or rot.get("falhas", 0) >= 3:
            continue
        if rot.get("renderizado") and (pasta / "video.mp4").exists():
            continue
        log(f"{rot['data']}: {rot['titulo']}")
        try:
            final, d, voz_usada, blocos_t = renderizar_um(rot, cfg, pasta)
        except VozIndisponivel as e:
            if "GEMINI_API_KEY" in str(e):
                log(f"  {e}")      # só espera a chave, sem mexer no roteiro
                continue
            # sem cota ou erro do Gemini: espera a próxima execução; depois de 3 vezes sai com a voz reserva
            rot["esperas_voz"] = rot.get("esperas_voz", 0) + 1
            rot["erro"] = str(e)[-300:]
            if rot["esperas_voz"] >= 3:
                rot["usar_reserva"] = True
                log("  a voz Gemini falhou em 3 execuções: a próxima sai com a voz reserva.")
            salvar_json(arq, rot)
            log(f"  esperando a voz: {e}")
            continue
        except Exception as e:  # noqa: BLE001
            rot["falhas"] = rot.get("falhas", 0) + 1
            rot["erro"] = str(e)[-400:]
            salvar_json(arq, rot)
            log(f"  falhou ({str(e)[-300:]})")
            continue
        salvar_json(pasta / "meta.json", {"titulo": rot["titulo"][:100],
                                          "descricao": descricao_final({**rot, "blocos": blocos_t}, cfg),
                                          "tags": rot.get("tags", [])})
        rot.update({"renderizado": True, "duracao_final": round(d, 1), "voz": voz_usada})
        rot.pop("erro", None)
        salvar_json(arq, rot)
        feitos += 1
        log(f"  pronto: {final} ({d / 60:.1f} min)")
    log(f"Vídeos longos renderizados: {feitos}.")


# ───────────────────────────── YouTube ─────────────────────────────

def enviar_capa(token, vid, jpg):
    if not jpg.exists():
        return False
    try:
        cortes._yt_req(f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}", "POST",
                       jpg.read_bytes(), {"Authorization": f"Bearer {token}", "Content-Type": "image/jpeg"}, 120)
        return True
    except urllib.error.HTTPError as e:
        log(f"  miniatura não enviada ({e.code}: {e.read()[:200]!r}); o canal precisa estar verificado por telefone.")
        return False


def postar(cfg):
    lg = cfg_longos(cfg)
    if not cfg.get("postagem", {}).get("ativa"):
        log("Postagem desligada no config-cortes.yml.")
        return
    token = cortes.token_youtube()
    if not token:
        log("Sem os secrets do YouTube: o vídeo fica só no artefato da execução.")
        return
    cortes.conferir_canal(token, cfg)
    cfg_post = {**cfg, "postagem": {**cfg["postagem"], "categoria": lg.get("categoria", cfg["postagem"].get("categoria", "22"))}}
    agora = dt.datetime.now(TZ)
    for arq in sorted(DIR_ROT.glob("*.json")):
        rot = ler_json(arq, {}) or {}
        if not rot.get("renderizado") or rot.get("youtube_id"):
            continue
        pasta = DIR_SAIDA / rot["data"]
        if not (pasta / "video.mp4").exists():
            continue
        quando = cortes.horario(rot["data"], lg.get("horario", "20:00"))
        while quando < agora + dt.timedelta(minutes=20):
            quando += dt.timedelta(days=1)
        try:
            vid = cortes.enviar_video(token, pasta / "video.mp4", ler_json(pasta / "meta.json"), cfg_post, quando)
        except (urllib.error.HTTPError, urllib.error.URLError, KeyError) as e:
            det = e.read()[:300] if isinstance(e, urllib.error.HTTPError) else e
            log(f"{rot['data']}: envio falhou ({det}); tenta de novo na próxima execução.")
            continue
        capa_ok = enviar_capa(token, vid, pasta / "capa.jpg")
        modo = cortes.modo_postagem(cfg)
        no_ar = quando if modo == "agendado" else agora
        rot.update({"youtube_id": vid, "youtube": f"https://youtu.be/{vid}", "no_ar": no_ar.isoformat(timespec="minutes"),
                    "visibilidade": cortes.ROTULO_VIS[modo], "miniatura": capa_ok})
        salvar_json(arq, rot)
        log(f"{rot['data']}: https://youtu.be/{vid} — {rot['visibilidade']}")
        if os.environ.get("GH_TOKEN"):
            intro = {"privado": "Subiu como **privado**: assista no YouTube Studio e publique se aprovar.",
                     "nao_listado": "Subiu como **não listado**: assista pelo link e publique se aprovar.",
                     "agendado": f"Agendado para ficar público em {quando.strftime('%d/%m %H:%M')}.",
                     "publico": "Já está público."}[modo]
            corpo = (f"**{rot['titulo']}** — {rot['youtube']}\n\n{intro}\n\n"
                     f"Duração: {cortes.hms(rot.get('duracao_final', 0))} · voz: {rot.get('voz', '')} · "
                     f"miniatura: {'enviada' if capa_ok else 'não enviada (coloque a capa.jpg do artefato pelo Studio)'}\n\n"
                     f"Studio: https://studio.youtube.com/video/{vid}/edit")
            try:
                cortes.gh("issue", "create", "--repo", cortes.REPO, "--title", f"🎙️ Vídeo longo de {rot['data']}",
                          "--body", corpo)
            except RuntimeError as e:
                log(f"Issue não criada ({e}).")


# ───────────────────────────── teste da voz ─────────────────────────────

def narrar_teste(cfg, texto):
    pasta = DIR_TMP / "teste"
    rot = {"blocos": [{"texto": texto, "frase": "teste"}]}
    prov = "gemini" if os.environ.get("GEMINI_API_KEY") else "edge"
    narr, dur, palavras, _, voz = narrar(rot, cfg, pasta, prov)
    log(f"{narr} — {dur:.1f}s, voz {voz}; {len(palavras)} palavras com tempo")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("comando", choices=["pauta", "salvar", "renderizar", "postar", "narrar-teste"])
    ap.add_argument("arquivo", nargs="?")
    ap.add_argument("--forcar", action="store_true")
    a = ap.parse_args()
    cfg = cortes.ler_cfg()
    if a.comando == "pauta":
        pauta(cfg)
    elif a.comando == "salvar":
        if not a.arquivo:
            sys.exit("Uso: longos.py salvar .longos/roteiro.json")
        salvar(a.arquivo, cfg, a.forcar)
    elif a.comando == "renderizar":
        renderizar(cfg)
    elif a.comando == "postar":
        postar(cfg)
    elif a.comando == "narrar-teste":
        narrar_teste(cfg, a.arquivo or "Existe um momento na vida em que você percebe que esperar não é mais uma opção.")


if __name__ == "__main__":
    main()
