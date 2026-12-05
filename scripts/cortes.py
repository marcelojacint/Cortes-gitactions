#!/usr/bin/env python3
"""Canal de cortes: coleta, seleção (feita pela tarefa agendada do Claude), corte, legenda e postagem.

Comandos:
  coletar        (GitHub Actions) lê o feed das fontes liberadas e guarda a transcrição dos vídeos novos
  exportar       (Claude) prepara .cortes/pendentes.json e .cortes/video_<id>.txt para escolher os trechos
  salvar ARQ     (Claude) valida a escolha e grava cortes/roteiros/AAAA-MM-DD.json
  renderizar     (GitHub Actions) baixa só os trechos, reenquadra em 9:16, legenda e narra o comentário
  postar         (GitHub Actions) envia ao YouTube e abre a issue de revisão
  canal          (GitHub Actions, uma vez) descrição do canal e vídeos antigos como privados
"""
import argparse
import asyncio
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import editor_hf

import yaml

RAIZ = Path(__file__).resolve().parent.parent
ARQ_CFG = RAIZ / "config-cortes.yml"
DIR_TRANS = RAIZ / "data" / "transcricoes"
ARQ_VISTOS = RAIZ / "data" / "vistos.json"
DIR_ROT = RAIZ / "cortes" / "roteiros"
ARQ_PROD = RAIZ / "cortes" / "produzidos.json"
DIR_TMP = RAIZ / ".cortes"
DIR_SAIDA = RAIZ / "saida"
TZ = ZoneInfo("America/Sao_Paulo")
HOJE = dt.datetime.now(TZ).date().isoformat()
W, H, FPS = 1080, 1920, 30
REPO = os.environ.get("GITHUB_REPOSITORY", "marcelojacint/Cortes-gitactions")
AUTORIZADAS = {"confirmada", "publica"}


# ───────────────────────────── utilidades ─────────────────────────────

def log(msg):
    print(msg, flush=True)


def ler_json(caminho, padrao=None):
    try:
        return json.loads(Path(caminho).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return padrao


def salvar_json(caminho, dados):
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    Path(caminho).write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ler_cfg():
    return yaml.safe_load(ARQ_CFG.read_text(encoding="utf-8"))


def rodar(cmd, timeout=1800):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} falhou ({r.returncode}): {(r.stderr or r.stdout)[-1500:]}")
    return r.stdout


def seg(valor):
    """'1:02:03', '02:03', '123.5' ou 123.5 → segundos."""
    if isinstance(valor, (int, float)):
        return float(valor)
    partes = [float(p) for p in str(valor).strip().replace(",", ".").split(":")]
    total = 0.0
    for p in partes:
        total = total * 60 + p
    return total


def hms(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def fontes_ativas(cfg):
    return [f for f in cfg.get("fontes", []) if f.get("canal_id") and f.get("autorizacao") in AUTORIZADAS]


def cookies_ytdlp():
    """Secret YT_COOKIES (cookies.txt do navegador, formato Netscape): ajuda quando o YouTube barra o servidor."""
    txt = os.environ.get("YT_COOKIES", "").strip()
    if not txt:
        return []
    # Aceita o arquivo colado de qualquer jeito: com ou sem o cabeçalho, com TAB ou com espaços
    # entre as colunas (copiar de um chat troca TAB por espaços e o yt-dlp recusa a linha).
    linhas = ["# Netscape HTTP Cookie File"]
    for bruta in txt.splitlines():
        lin = bruta.strip()
        if not lin or (lin.startswith("#") and not lin.startswith("#HttpOnly_")):
            continue
        partes = lin.split()
        if len(partes) < 6:
            continue
        valor = " ".join(partes[6:]) if len(partes) > 6 else ""
        linhas.append("\t".join(partes[:6] + [valor]))
    arq = DIR_TMP / "cookies.txt"
    arq.parent.mkdir(parents=True, exist_ok=True)
    arq.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    return ["--cookies", str(arq)]


def ytdlp_base():
    return ["yt-dlp", "--no-warnings", "--no-progress", "--retries", "5", "--sleep-requests", "1",
            *cookies_ytdlp()]


# ───────────────────────────── coleta ─────────────────────────────

def feed(canal_id):
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={canal_id}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (cortes-gitactions)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raiz = ET.fromstring(r.read())
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    itens = []
    for e in raiz.findall("a:entry", ns):
        link = e.find("a:link", ns)
        href = link.get("href", "") if link is not None else ""
        itens.append({"id": e.findtext("yt:videoId", "", ns), "titulo": e.findtext("a:title", "", ns),
                      "publicado": e.findtext("a:published", "", ns), "short": "/shorts/" in href})
    return itens


def ler_json3(arq):
    """Legenda json3 do YouTube → linhas [ini, fim, texto] de até ~10 s."""
    dados = ler_json(arq, {}) or {}
    pedacos = []
    for ev in dados.get("events", []):
        txt = "".join(s.get("utf8", "") for s in ev.get("segs", []) or []).replace("\n", " ").strip()
        if not txt or "tStartMs" not in ev:
            continue
        ini = ev["tStartMs"] / 1000
        fim = ini + ev.get("dDurationMs", 0) / 1000
        pedacos.append([ini, fim, re.sub(r"\s+", " ", txt)])
    linhas, atual = [], None
    for ini, fim, txt in pedacos:
        if atual and ini - atual[0] < 10 and len(atual[2]) < 220:
            atual[1] = max(atual[1], fim)
            atual[2] = f"{atual[2]} {txt}"
        else:
            if atual:
                linhas.append(atual)
            atual = [ini, fim, txt]
    if atual:
        linhas.append(atual)
    return [[round(a, 2), round(b, 2), t] for a, b, t in linhas]


def baixar_legendas(vid):
    pasta = DIR_TMP / "legendas" / vid
    shutil.rmtree(pasta, ignore_errors=True)
    pasta.mkdir(parents=True, exist_ok=True)
    rodar([*ytdlp_base(), "--skip-download", "--write-subs", "--write-auto-subs",
           "--sub-langs", "pt-orig,pt,pt-BR,pt.*", "--sub-format", "json3", "--write-info-json",
           "-o", str(pasta / "%(id)s.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"], timeout=600)
    info = ler_json(pasta / f"{vid}.info.json", {}) or {}
    subs = sorted(pasta.glob(f"{vid}.*.json3"))
    # legenda feita por pessoa primeiro, depois a automática original em português
    manuais = set((info.get("subtitles") or {}).keys())
    ordem = sorted(subs, key=lambda p: (p.suffixes[0].strip(".") not in manuais,
                                        p.suffixes[0].strip(".") not in ("pt-orig", "pt", "pt-BR")))
    linhas = ler_json3(ordem[0]) if ordem else []
    return info, linhas


def coletar(cfg):
    lim = cfg["coleta"]
    vistos = ler_json(ARQ_VISTOS, {}) or {}
    novos, avisos = 0, []
    fontes = fontes_ativas(cfg)
    if not fontes:
        log("Nenhuma fonte liberada (autorizacao confirmada ou publica) com canal_id no config.")
    for f in fontes:
        try:
            itens = feed(f["canal_id"])
        except Exception as e:  # noqa: BLE001
            avisos.append(f"feed de {f['nome']} falhou: {e}")
            continue
        log(f"{f['nome']}: {len(itens)} vídeo(s) no feed.")
        for it in itens[: lim["por_fonte"]]:
            vid = it["id"]
            v = vistos.get(vid, {})
            if v.get("status") in ("ok", "curto", "velho", "short", "sem_legenda", "longo") or v.get("tentativas", 0) >= 3:
                continue
            if it["short"]:
                vistos[vid] = {"status": "short", "data": HOJE}
                continue
            pub = dt.datetime.fromisoformat(it["publicado"].replace("Z", "+00:00")) if it["publicado"] else None
            if pub and (dt.datetime.now(dt.timezone.utc) - pub).days > lim["max_dias"]:
                vistos[vid] = {"status": "velho", "data": HOJE}
                continue
            if novos >= lim["max_por_dia"]:
                break
            try:
                info, linhas = baixar_legendas(vid)
            except Exception as e:  # noqa: BLE001
                vistos[vid] = {"status": "falhou", "tentativas": v.get("tentativas", 0) + 1, "erro": str(e)[-300:]}
                avisos.append(f"{vid} ({it['titulo'][:50]}): {str(e)[-200:]}")
                continue
            dur = info.get("duration") or 0
            if dur and dur < lim["duracao_min_s"]:
                vistos[vid] = {"status": "curto", "data": HOJE}
                continue
            if dur > lim["duracao_max_s"]:
                vistos[vid] = {"status": "longo", "data": HOJE}
                continue
            if not linhas:
                vistos[vid] = {"status": "sem_legenda", "data": HOJE}
                continue
            salvar_json(DIR_TRANS / f"{vid}.json", {
                "id": vid, "titulo": info.get("title") or it["titulo"], "fonte": f["nome"],
                "canal_id": f["canal_id"], "canal": info.get("channel") or f["nome"],
                "url": f"https://www.youtube.com/watch?v={vid}", "publicado": it["publicado"],
                "duracao": dur, "coletado": HOJE, "linhas": linhas})
            vistos[vid] = {"status": "ok", "data": HOJE, "fonte": f["nome"]}
            novos += 1
            log(f"  + {vid} — {it['titulo'][:70]} ({hms(dur)})")
    # poda: transcrições velhas e vistos antigos
    limite = (dt.date.today() - dt.timedelta(days=lim["guardar_dias"])).isoformat()
    for arq in DIR_TRANS.glob("*.json"):
        if (ler_json(arq, {}) or {}).get("coletado", HOJE) < limite:
            arq.unlink()
    salvar_json(ARQ_VISTOS, vistos)
    log(f"Coleta: {novos} transcrição(ões) nova(s).")
    for a in avisos:
        log(f"AVISO: {a}")
    if avisos and not novos and len(avisos) >= 2:
        log("Se os erros dizem 'Sign in to confirm you're not a bot', o YouTube barrou o servidor: "
            "crie o secret YT_COOKIES (veja o README).")


# ───────────────────────────── exportar / salvar (tarefa do Claude) ─────────────────────────────

def usados(prod):
    por_video = {}
    for c in prod.get("cortes", []):
        por_video.setdefault(c["video_id"], []).append((c["ini"], c["fim"]))
    return por_video


def roteiros_pendentes():
    """Trechos já escolhidos mas ainda não postados também contam como usados."""
    lista = []
    for arq in sorted(DIR_ROT.glob("*.json")):
        rot = ler_json(arq, {}) or {}
        for c in rot.get("cortes", []):
            if not c.get("youtube_id"):
                lista.append((rot.get("data"), c))
    return lista


def exportar(cfg):
    prod = ler_json(ARQ_PROD, {"cortes": []})
    uso = usados(prod)
    for _, c in roteiros_pendentes():
        uso.setdefault(c["video_id"], []).append((c["ini"], c["fim"]))
    trans = [ler_json(a) for a in DIR_TRANS.glob("*.json")]
    trans = [t for t in trans if t and len(uso.get(t["id"], [])) < cfg["cortes"]["max_por_video"]]
    # prioridade: vídeos ainda não cortados, dos mais novos para os mais velhos
    trans.sort(key=lambda t: (len(uso.get(t["id"], [])), -dt.datetime.fromisoformat(
        (t.get("publicado") or "2000-01-01T00:00:00+00:00").replace("Z", "+00:00")).timestamp()))
    escolhidos = trans[: cfg["cortes"]["exportar_videos"]]
    DIR_TMP.mkdir(parents=True, exist_ok=True)
    for velho in DIR_TMP.glob("video_*.txt"):
        velho.unlink()
    videos = []
    for t in escolhidos:
        arq = DIR_TMP / f"video_{t['id']}.txt"
        arq.write_text("\n".join(f"[{hms(a)}–{hms(b)}] {txt}" for a, b, txt in t["linhas"]) + "\n", encoding="utf-8")
        videos.append({"video_id": t["id"], "titulo": t["titulo"], "fonte": t["fonte"], "canal": t["canal"],
                       "publicado": t.get("publicado", "")[:10], "duracao": hms(t.get("duracao") or 0),
                       "transcricao": str(arq.relative_to(RAIZ)),
                       "trechos_ja_usados": [f"{hms(a)}–{hms(b)}" for a, b in sorted(uso.get(t["id"], []))]})
    ultimos = [{"titulo": c.get("titulo"), "fonte": c.get("fonte"), "data": c.get("data"),
                "views": c.get("views")} for c in prod.get("cortes", [])[-30:]]
    saida = {"data": HOJE, "cortes_por_dia": cfg["cortes"]["por_dia"],
             "duracao_s": [cfg["cortes"]["duracao_min_s"], cfg["cortes"]["duracao_max_s"]],
             "horarios": cfg["postagem"]["horarios"], "canal": cfg["canal"]["nome"],
             "videos": videos, "ultimos_cortes": ultimos,
             "fontes_liberadas": [f["nome"] for f in fontes_ativas(cfg)]}
    salvar_json(DIR_TMP / "pendentes.json", saida)
    log(f"{len(videos)} vídeo(s) exportado(s) em .cortes/pendentes.json "
        f"({sum(len(t['linhas']) for t in escolhidos)} linhas de transcrição).")
    if not videos:
        log("Sem transcrição disponível: nada a cortar hoje.")


def sobrepoe(a, b, folga=3.0):
    return a[0] < b[1] + folga and b[0] < a[1] + folga


def salvar(arq, cfg, forcar=False, agora=False):
    dados = ler_json(arq)
    erros = []
    if not isinstance(dados, dict) or not isinstance(dados.get("cortes"), list):
        sys.exit("ERRO: o arquivo precisa ser {\"cortes\": [...]}")
    lim = cfg["cortes"]
    if not 1 <= len(dados["cortes"]) <= lim["por_dia"]:
        erros.append(f"use de 1 a {lim['por_dia']} cortes")
    prod = ler_json(ARQ_PROD, {"cortes": []})
    uso = usados(prod)
    destino = DIR_ROT / f"{HOJE}.json"
    existente = ler_json(destino, {}) or {}
    if existente and any(c.get("youtube_id") or c.get("renderizado") for c in existente.get("cortes", [])) and not forcar:
        sys.exit(f"ERRO: o roteiro de {HOJE} já foi renderizado/postado. Use --forcar para trocar.")
    for data_rot, c in roteiros_pendentes():
        if data_rot != HOJE:
            uso.setdefault(c["video_id"], []).append((c["ini"], c["fim"]))
    limpos = []
    for i, c in enumerate(dados["cortes"], 1):
        p = f"corte {i}"
        t = ler_json(DIR_TRANS / f"{c.get('video_id', '')}.json")
        if not t:
            erros.append(f"{p}: video_id '{c.get('video_id')}' não está nas transcrições")
            continue
        try:
            ini, fim = seg(c["inicio"]), seg(c["fim"])
        except (KeyError, ValueError):
            erros.append(f"{p}: 'inicio' e 'fim' são obrigatórios (mm:ss ou h:mm:ss)")
            continue
        dur = fim - ini
        if not lim["duracao_min_s"] <= dur <= lim["duracao_max_s"]:
            erros.append(f"{p}: duração {dur:.0f}s fora de {lim['duracao_min_s']}–{lim['duracao_max_s']}s")
        if t.get("duracao") and fim > t["duracao"]:
            erros.append(f"{p}: fim {hms(fim)} passa do fim do vídeo ({hms(t['duracao'])})")
        for a, b in uso.get(t["id"], []):
            if sobrepoe((ini, fim), (a, b)):
                erros.append(f"{p}: repete trecho já usado ({hms(a)}–{hms(b)})")
        for outro in limpos:
            if outro["video_id"] == t["id"] and sobrepoe((ini, fim), (outro["ini"], outro["fim"])):
                erros.append(f"{p}: sobrepõe outro corte do dia")
        campos = {"titulo": (12, 90), "gancho": (6, 42), "contexto": (10, 90), "descricao": (40, 450)}
        for k, (mn, mx) in campos.items():
            v = str(c.get(k, "")).strip()
            if not mn <= len(v) <= mx:
                erros.append(f"{p}: '{k}' com {len(v)} caracteres (precisa de {mn} a {mx})")
        com = str(c.get("comentario", "")).strip()
        if len(com) > 170:
            erros.append(f"{p}: 'comentario' com {len(com)} caracteres (máx. 170)")
        tags = c.get("tags", [])
        if not isinstance(tags, list) or not 3 <= len(tags) <= 10:
            erros.append(f"{p}: 'tags' precisa de 3 a 10 termos")
        if "#shorts" in str(c.get("titulo", "")).lower():
            erros.append(f"{p}: não coloque #shorts no título (entra sozinho)")
        limpos.append({"video_id": t["id"], "ini": round(ini, 2), "fim": round(fim, 2),
                       "fonte": t["fonte"], "canal": t["canal"], "url": t["url"], "titulo_original": t["titulo"],
                       "titulo": str(c.get("titulo", "")).strip(), "gancho": str(c.get("gancho", "")).strip(),
                       "contexto": str(c.get("contexto", "")).strip(), "comentario": com,
                       "descricao": str(c.get("descricao", "")).strip(), "tags": [str(x).strip() for x in tags][:10]})
    if erros:
        for e in erros:
            log(f"ERRO: {e}")
        sys.exit(1)
    salvar_json(destino, {"data": HOJE, "criado": dt.datetime.now(TZ).isoformat(timespec="seconds"),
                          **({"publicar_agora": True} if agora else {}), "cortes": limpos})
    log(f"Roteiro salvo em {destino.relative_to(RAIZ)}: {len(limpos)} corte(s), "
        f"{sum(c['fim'] - c['ini'] for c in limpos):.0f}s no total.")


# ───────────────────────────── renderização ─────────────────────────────

def baixar_trecho(c, pasta):
    """Baixa só o trecho (com 2 s de folga) em até 1080p. CORTES_FONTE_LOCAL aponta um arquivo para testes."""
    local = os.environ.get("CORTES_FONTE_LOCAL")
    if local:
        return Path(local), 0.0
    ini = max(0.0, c["ini"] - 2)
    fim = c["fim"] + 2
    for velho in pasta.glob("fonte.*"):
        velho.unlink()
    # Ordem: arquivos https comuns primeiro (o ffmpeg pula direto para o trecho com range requests); depois HLS
    # (pula por segmento); por último o que houver. Em live longa, um manifesto DASH segmentado faz o ffmpeg
    # ler tudo desde o início (1h45 de 1080p estourou 20 min na internet de casa).
    formatos = ["bv*[height<=1080][ext=mp4][protocol=https]+ba[ext=m4a][protocol=https]"
                "/bv*[height<=1080][protocol=https]+ba[protocol=https]/b[height<=1080][protocol=https]",
                "b[height<=1080][protocol*=m3u8]/bv*[height<=1080][protocol*=m3u8]+ba[protocol*=m3u8]",
                "b[acodec!=none][vcodec!=none][height<=720]/18/bv*[height<=1080]+ba/b"]
    erros = []
    for n, fmt in enumerate(formatos, 1):
        for velho in pasta.glob("fonte*"):
            velho.unlink()
        log(f"  baixando {hms(ini)}–{hms(fim)} de {c['video_id']} (formato {n})")
        try:
            rodar([*ytdlp_base(), "-f", fmt, "--download-sections", f"*{ini:.2f}-{fim:.2f}",
                   "--force-keyframes-at-cuts", "--merge-output-format", "mp4",
                   "-o", str(pasta / "fonte.%(ext)s"), c["url"]], timeout=600)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            curto = "demorou mais de 10 min" if isinstance(e, subprocess.TimeoutExpired) else str(e)[-200:]
            log(f"  formato {n} falhou: {curto}")
            erros.append(f"formato {n}: {curto}")
            continue
        arq = escolher_fonte(pasta)
        if arq:
            log(f"  trecho baixado: {arq.name} ({arq.stat().st_size / 1e6:.1f} MB)")
            return arq, ini
        log(f"  formato {n} veio sem som: {sorted(f.name for f in pasta.glob('fonte*'))}")
        erros.append(f"formato {n}: sem áudio")
    raise RuntimeError("não consegui baixar o trecho com som (" + "; ".join(erros) + ")")


def streams(arq):
    out = rodar(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(arq)])
    return {t.strip() for t in out.split() if t.strip()}


def escolher_fonte(pasta):
    """O arquivo do trecho com vídeo e áudio. O yt-dlp pode deixar as partes (fonte.f137.mp4, fonte.f140.m4a)
    ao lado do arquivo juntado; se só houver as partes, junta aqui."""
    arqs = sorted(pasta.glob("fonte*"), key=lambda a: (a.name != "fonte.mp4", a.name))
    tipos = {a: streams(a) for a in arqs if a.stat().st_size > 1000}
    for a, t in tipos.items():
        if {"video", "audio"} <= t:
            return a
    vid = next((a for a, t in tipos.items() if "video" in t), None)
    aud = next((a for a, t in tipos.items() if t == {"audio"}), None)
    if vid and aud:
        junto = pasta / "fonte_junto.mp4"
        rodar(["ffmpeg", "-y", "-v", "error", "-i", str(vid), "-i", str(aud), "-map", "0:v:0", "-map", "1:a:0",
               "-c", "copy", str(junto)])
        if {"video", "audio"} <= streams(junto):
            return junto
    return None


def duracao(arq):
    out = rodar(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(arq)])
    return float(out.strip() or 0)


def palavras_whisper(wav):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    try:
        modelo = WhisperModel(os.environ.get("WHISPER_MODELO", "small"), device="cpu", compute_type="int8")
        # passa o áudio já decodificado: o faster-whisper abre arquivos com o PyAV, e versões novas do PyAV
        # recusam o parâmetro que ele usa ("unexpected keyword argument 'metadata_errors'")
        import wave
        import numpy as np
        with wave.open(str(wav), "rb") as w:
            audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        segs, _ = modelo.transcribe(audio, language="pt", word_timestamps=True, vad_filter=True,
                                    beam_size=1, condition_on_previous_text=False)
        pal = [(w.start, w.end, w.word.strip()) for s in segs for w in (s.words or []) if w.word.strip()]
        return pal or None
    except Exception as e:  # noqa: BLE001
        log(f"Whisper falhou ({e}); uso a legenda do YouTube.")
        return None


def palavras_da_transcricao(c, dur):
    """Plano B: espalha as palavras da legenda do YouTube pelo tempo de cada linha."""
    t = ler_json(DIR_TRANS / f"{c['video_id']}.json", {}) or {}
    pal = []
    for a, b, txt in t.get("linhas", []):
        if b < c["ini"] or a > c["fim"]:
            continue
        ws = txt.split()
        passo = (b - a) / max(len(ws), 1)
        for i, w in enumerate(ws):
            ini = a + i * passo - c["ini"]
            if 0 <= ini <= dur:
                pal.append((ini, ini + passo, w))
    return pal


def ass_txt(s):
    return str(s).replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def ts_ass(s):
    s = max(0.0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def quebrar(texto, limite):
    linhas, atual = [], ""
    for p in texto.split():
        if atual and len(atual) + 1 + len(p) > limite:
            linhas.append(atual)
            atual = p
        else:
            atual = f"{atual} {p}".strip()
    if atual:
        linhas.append(atual)
    return linhas


def montar_ass(c, palavras, dur, cfg, caminho, y_video, h_video):
    leg = cfg["legenda"]
    fonte = leg.get("fonte", "Inter")
    y_leg = min(H - 330, y_video + h_video + 150)
    cab = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Gancho,{fonte},76,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,6,0,8,70,70,0,1
Style: Contexto,{fonte},40,&H00E6E6E6,&H00E6E6E6,&H70000000,&H70000000,0,0,0,0,100,100,0,0,3,14,0,8,90,90,0,1
Style: Legenda,{fonte},84,{leg.get('cor', '&H00FFFFFF')},&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,7,3,8,60,60,0,1
Style: Marca,{fonte},38,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,3,0,8,60,60,0,1
Style: Credito,{fonte},32,&H00D0D0D0,&H00D0D0D0,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,60,60,0,1
Style: Comentario,{fonte},64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,5,0,5,90,90,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    fim = ts_ass(dur)
    marca = ass_txt(cfg["canal"]["nome"]).upper()
    ev.append(f"Dialogue: 2,0:00:00.00,{fim},Marca,,0,0,0,,{{\\pos({W // 2},150)}}{marca}")
    gancho = quebrar(ass_txt(c["gancho"]).upper(), 20)
    y_g = max(230, y_video - 120 - 90 * len(gancho))
    ev.append(f"Dialogue: 3,0:00:00.00,{fim},Gancho,,0,0,0,,{{\\pos({W // 2},{y_g})}}"
              + "\\N".join(gancho))
    ev.append(f"Dialogue: 3,0:00:00.20,0:00:04.20,Contexto,,0,0,0,,{{\\fad(200,300)\\pos({W // 2},{y_video + 24})}}"
              + "\\N".join(quebrar(ass_txt(c["contexto"]), 42)))
    cred = f"Fonte: {ass_txt(c['canal'])} · vídeo completo na descrição"
    ev.append(f"Dialogue: 2,0:00:00.00,{fim},Credito,,0,0,0,,{{\\pos({W // 2},{H - 190})}}{cred}")
    n = max(1, int(leg.get("palavras_por_tela", 3)))
    destaque = leg.get("destaque", "&H0000D7FF")
    for i in range(0, len(palavras), n):
        grupo = palavras[i:i + n]
        for j, (a, b, _) in enumerate(grupo):
            prox = grupo[j + 1][0] if j + 1 < len(grupo) else (palavras[i + n][0] if i + n < len(palavras) else b + 0.4)
            fim_w = min(max(b, prox), dur)
            if fim_w <= a:
                continue
            txt = " ".join((f"{{\\c{destaque}}}{ass_txt(w).upper()}{{\\c{leg.get('cor', '&H00FFFFFF')}}}"
                            if k == j else ass_txt(w).upper()) for k, (_, _, w) in enumerate(grupo))
            ev.append(f"Dialogue: 1,{ts_ass(a)},{ts_ass(fim_w)},Legenda,,0,0,0,,{{\\pos({W // 2},{y_leg})}}{txt}")
    Path(caminho).write_text(cab + "\n".join(ev) + "\n", encoding="utf-8")


def ass_comentario(texto, cfg, caminho, dur):
    cab = Path(caminho).with_suffix(".tmp")
    montar_ass({"gancho": "", "contexto": "", "canal": ""}, [], 0.01, cfg, cab, 600, 600)
    base = cab.read_text(encoding="utf-8").split("[Events]")[0]
    cab.unlink()
    linhas = "\\N".join(quebrar(ass_txt(texto), 26))
    ev = [f"Dialogue: 1,0:00:00.00,{ts_ass(dur)},Comentario,,0,0,0,,{{\\fad(250,200)\\pos({W // 2},{H // 2 - 80})}}{linhas}",
          f"Dialogue: 1,0:00:00.00,{ts_ass(dur)},Marca,,0,0,0,,{{\\pos({W // 2},{H - 420})}}"
          f"SIGA {ass_txt(cfg['canal']['handle']).upper()}"]
    Path(caminho).write_text(base + "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
                             "Effect, Text\n" + "\n".join(ev) + "\n", encoding="utf-8")


async def _tts(texto, voz, velocidade, destino):
    import edge_tts
    await edge_tts.Communicate(texto, voz, rate=velocidade).save(str(destino))


def narrar(texto, destino, cfg):
    for tentativa in range(3):
        try:
            asyncio.run(_tts(texto, cfg["voz"]["nome"], cfg["voz"].get("velocidade", "+0%"), destino))
            if Path(destino).stat().st_size > 1000:
                return True
        except Exception as e:  # noqa: BLE001
            log(f"Narração falhou ({e}); tentativa {tentativa + 1}.")
            time.sleep(3)
    return False


def filtro_esc(caminho):
    return str(caminho).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


# Mesmas configurações em todas as partes de um corte, para juntar com -c copy (sem perder qualidade nem tempo).
CODIF = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS),
         "-video_track_timescale", "15360", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
         "-movflags", "+faststart"]


def gravar_mp4(cmd, destino):
    """Grava num nome temporário que ainda termina em .mp4 e só renomeia quando o ffmpeg termina sem erro:
    um render interrompido pode deixar um arquivo curto que ainda toca (e iria para o YouTube)."""
    tmp = destino.with_name(destino.stem + ".parcial.mp4")
    tmp.unlink(missing_ok=True)
    rodar([*cmd, str(tmp)])
    tmp.replace(destino)
    return destino


def quadros(video, pasta, dur_fala):
    """Três quadros em tamanho real para conferir o corte sem assistir: o gancho (1 s), o meio da fala
    e o fim (o cartão do comentário, se houver). Vão junto com o vídeo no artefato da execução."""
    pasta.mkdir(parents=True, exist_ok=True)
    total = duracao(video)
    for nome, t in (("1-gancho", min(1.0, total / 3)), ("2-meio", dur_fala / 2), ("3-fim", max(0.0, total - 1.2))):
        try:
            rodar(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                   "-q:v", "3", str(pasta / f"{nome}.jpg")])
        except Exception as e:  # noqa: BLE001
            log(f"Quadro {nome} não saiu ({e}).")


def renderizar_corte_hf(c, cfg, pasta, fonte, desloc, dur, w_fg, vw, vh, palavras):
    """Base no ffmpeg (fundo desfocado + vídeo no centro, áudio normalizado) e acabamento no HyperFrames."""
    y_v = editor_hf.Y_VIDEO
    h_fg = min(int(round(w_fg * vh / vw / 2) * 2), 610)
    filtro = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,"
              f"eq=brightness=-0.30:saturation=0.8[bg];"
              f"[0:v]scale={w_fg}:-2,crop={W}:min(ih\\,{h_fg})[fg];"
              f"[bg][fg]overlay=(W-w)/2:{y_v},fps={FPS},format=yuv420p[v];"
              f"[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    base = pasta / "base.mp4"
    gravar_mp4(["ffmpeg", "-y", "-v", "error", "-ss", f"{desloc:.2f}", "-t", f"{dur:.2f}", "-i", str(fonte),
                "-filter_complex", filtro, "-map", "[v]", "-map", "[a]", *CODIF, "-g", str(FPS)], base)
    dur = round(min(dur, duracao(base)), 3)
    com = c.get("comentario", "").strip()
    mp3, d_com, d_voz = pasta / "comentario.mp3", 0.0, 0.0
    if com and narrar(com, mp3, cfg):
        d_voz = round(duracao(mp3), 3)
        d_com = round(d_voz + 0.8, 3)
    else:
        mp3 = None
    proj = pasta / "projeto"
    total = editor_hf.montar_projeto(proj, c, cfg, base, dur, palavras, h_fg, mp3, d_com, d_voz)
    erros = editor_hf.checar(proj, log)
    if erros:
        raise RuntimeError("check do HyperFrames: " + "; ".join(erros)[:500])
    final = editor_hf.renderizar(proj, pasta / "video.mp4", cfg.get("edicao", {}).get("qualidade", "delivery"))
    d_final = duracao(final)
    if abs(d_final - total) > 0.6:
        raise RuntimeError(f"vídeo saiu com {d_final:.1f}s, esperado {total:.1f}s")
    quadros(final, pasta / "quadros", dur)
    if os.environ.get("CORTES_LEVE"):
        versao_leve(final, pasta / "video_leve.mp4")
    for lixo in ("audio.wav", "base.mp4", "comentario.mp3"):
        (pasta / lixo).unlink(missing_ok=True)
    shutil.rmtree(proj, ignore_errors=True)
    for f_ in pasta.glob("fonte*"):
        f_.unlink()
    log(f"  editado no HyperFrames: {d_final:.1f}s")
    return final, d_final


def renderizar_corte(c, cfg, pasta):
    pasta.mkdir(parents=True, exist_ok=True)
    fonte, ini_arq = baixar_trecho(c, pasta)
    dur = round(c["fim"] - c["ini"], 2)
    desloc = max(0.0, c["ini"] - ini_arq) if not os.environ.get("CORTES_FONTE_LOCAL") else 0.0
    zoom = next((float(f.get("zoom", 1.0)) for f in cfg["fontes"] if f["nome"] == c["fonte"]), 1.0)
    w_fg = int(round(W * zoom / 2) * 2)
    # altura do vídeo central (16:9 por padrão)
    probe = rodar(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                   "-of", "csv=p=0:s=x", str(fonte)]).strip().split("x")
    vw, vh = (int(probe[0]), int(probe[1])) if len(probe) == 2 and probe[0] else (1920, 1080)
    h_fg = min(int(round(w_fg * vh / vw / 2) * 2), 1100)
    y_video = (H - h_fg) // 2
    wav = pasta / "audio.wav"
    rodar(["ffmpeg", "-y", "-v", "error", "-ss", f"{desloc:.2f}", "-t", f"{dur:.2f}", "-i", str(fonte),
           "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    palavras = palavras_whisper(wav) or palavras_da_transcricao(c, dur)
    if cfg.get("edicao", {}).get("editor", "hyperframes") == "hyperframes" and editor_hf.cli():
        try:
            return renderizar_corte_hf(c, cfg, pasta, fonte, desloc, dur, w_fg, vw, vh, palavras)
        except Exception as e:  # noqa: BLE001
            log(f"HyperFrames falhou ({str(e)[-300:]}); uso o editor ffmpeg.")
    ass = pasta / "legenda.ass"
    montar_ass(c, palavras, dur, cfg, ass, y_video, h_fg)
    fontsdir = "/usr/share/fonts"
    filtro = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:2,"
              f"eq=brightness=-0.28:saturation=0.8[bg];"
              f"[0:v]scale={w_fg}:-2,crop={W}:min(ih\\,{h_fg})[fg];"
              f"[bg][fg]overlay=(W-w)/2:{y_video},fps={FPS},"
              f"ass='{filtro_esc(ass)}':fontsdir='{fontsdir}',format=yuv420p[v];"
              f"[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    principal = pasta / "principal.mp4"
    gravar_mp4(["ffmpeg", "-y", "-v", "error", "-ss", f"{desloc:.2f}", "-t", f"{dur:.2f}", "-i", str(fonte),
                "-filter_complex", filtro, "-map", "[v]", "-map", "[a]", *CODIF], principal)
    final = pasta / "video.mp4"
    final.unlink(missing_ok=True)
    com = c.get("comentario", "").strip()
    mp3 = pasta / "comentario.mp3"
    if com and narrar(com, mp3, cfg):
        d_com = duracao(mp3) + 0.8
        ass_c = pasta / "comentario.ass"
        ass_comentario(com, cfg, ass_c, d_com)
        outro = pasta / "comentario.mp4"
        gravar_mp4(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                    "-i", f"color=c=0x101014:s={W}x{H}:r={FPS}:d={d_com:.2f}", "-i", str(mp3), "-filter_complex",
                    f"[0:v]ass='{filtro_esc(ass_c)}':fontsdir='{fontsdir}',format=yuv420p[v];"
                    f"[1:a]apad,atrim=0:{d_com:.2f},aresample=48000,loudnorm=I=-14:TP=-1.5,aresample=48000[a]",
                    "-map", "[v]", "-map", "[a]", *CODIF, "-t", f"{d_com:.2f}"], outro)
        # as duas partes saem com as mesmas configurações: junta sem codificar de novo
        lista = pasta / "partes.txt"
        lista.write_text(f"file '{principal.name}'\nfile '{outro.name}'\n", encoding="utf-8")
        gravar_mp4(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lista),
                    "-c", "copy", "-movflags", "+faststart"], final)
        lista.unlink(missing_ok=True)
    else:
        principal.replace(final)
    quadros(final, pasta / "quadros", dur)
    if os.environ.get("CORTES_LEVE"):
        versao_leve(final, pasta / "video_leve.mp4")
    for lixo in ("audio.wav", "principal.mp4", "comentario.mp4", "comentario.mp3", "partes.txt"):
        (pasta / lixo).unlink(missing_ok=True)
    for f_ in pasta.glob("fonte*"):
        f_.unlink()
    return final, duracao(final)


def versao_leve(origem, destino, limite_mb=3.6):
    """Cópia 720×1280 de até ~3,6 MB, para subir pelo YouTube Studio no navegador quando não há token."""
    d = duracao(origem)
    kbps = max(350, int(limite_mb * 8 * 1024 / d) - 80 - 10)
    base = ["ffmpeg", "-y", "-v", "error", "-i", str(origem), "-vf", "scale=720:1280", "-c:v", "libx264",
            "-preset", "slow", "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k", "-bufsize", f"{kbps * 2}k"]
    log_pass = str(Path(destino).with_suffix(""))
    rodar([*base, "-pass", "1", "-passlogfile", log_pass, "-an", "-f", "mp4", "/dev/null"])
    rodar([*base, "-pass", "2", "-passlogfile", log_pass, "-c:a", "aac", "-b:a", "80k", "-ac", "2",
           "-movflags", "+faststart", str(destino)])
    for f in Path(destino).parent.glob(Path(log_pass).name + "*.log*"):
        f.unlink()
    log(f"Versão leve: {Path(destino).stat().st_size / 1048576:.2f} MB ({kbps} kbps)")


def descricao_final(c, cfg):
    tags = [t for t in c.get("tags", []) if t][:3]
    hashtags = " ".join("#" + re.sub(r"[^\wÀ-ÿ]", "", t.title().replace(" ", "")) for t in tags)
    return (f"{c['descricao']}\n\n"
            f"🎬 Vídeo completo: {c['url']}\n"
            f"Canal original: {c['canal']}\n"
            f"Trecho: {hms(c['ini'])} a {hms(c['fim'])}\n\n"
            f"Corte, legenda e contexto feitos pelo {cfg['canal']['nome']} ({cfg['canal']['handle']}). "
            f"Todo o crédito do conteúdo é de {c['fonte']}. É o dono do conteúdo e quer ajustar ou remover? "
            f"Comente aqui.\n\n{hashtags} #shorts").strip()


def renderizar(cfg):
    feitos = 0
    for arq in sorted(DIR_ROT.glob("*.json")):
        rot = ler_json(arq, {}) or {}
        mudou = False
        for i, c in enumerate(rot.get("cortes", []), 1):
            if c.get("renderizado") or c.get("youtube_id") or c.get("falhas", 0) >= 3:
                continue
            pasta = DIR_SAIDA / rot["data"] / f"{i}"
            try:
                final, d = renderizar_corte(c, cfg, pasta)
            except Exception as e:  # noqa: BLE001
                c["falhas"] = c.get("falhas", 0) + 1
                c["erro"] = str(e)[-400:]
                mudou = True
                log(f"{rot['data']} corte {i}: falhou ({str(e)[-300:]})")
                continue
            salvar_json(pasta / "meta.json", {"titulo": f"{c['titulo']} #shorts"[:100],
                                              "descricao": descricao_final(c, cfg), "tags": c.get("tags", [])})
            c.update({"renderizado": True, "duracao_final": round(d, 1)})
            c.pop("erro", None)
            mudou = True
            feitos += 1
            log(f"{rot['data']} corte {i}: {final.relative_to(RAIZ)} ({d:.1f}s) — {c['titulo']}")
        if mudou:
            salvar_json(arq, rot)
    log(f"Renderização: {feitos} corte(s) pronto(s).")


# ───────────────────────────── YouTube ─────────────────────────────

def _yt_req(url, metodo="GET", corpo=None, cab=None, timeout=120):
    req = urllib.request.Request(url, data=corpo, method=metodo, headers=cab or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, dict(r.headers), r.read()


def token_youtube():
    cid, sec, ref = (os.environ.get(k, "").strip() for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"))
    if not (cid and sec and ref):
        return None
    corpo = urllib.parse.urlencode({"client_id": cid, "client_secret": sec, "refresh_token": ref,
                                    "grant_type": "refresh_token"}).encode()
    try:
        _, _, r = _yt_req("https://oauth2.googleapis.com/token", "POST", corpo,
                          {"Content-Type": "application/x-www-form-urlencoded"}, 30)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"o Google recusou o token ({e.code}: {e.read()[:200]!r}). Gere um refresh token "
                           "novo e atualize o secret YT_REFRESH_TOKEN.") from e
    return json.loads(r)["access_token"]


def api(token, metodo, caminho, params=None, corpo=None):
    url = f"https://www.googleapis.com/youtube/v3/{caminho}?" + urllib.parse.urlencode(params or {})
    cab = {"Authorization": f"Bearer {token}"}
    dados = None
    if corpo is not None:
        cab["Content-Type"] = "application/json; charset=UTF-8"
        dados = json.dumps(corpo).encode()
    _, _, r = _yt_req(url, metodo, dados, cab)
    return json.loads(r) if r else {}


def conferir_canal(token, cfg):
    """Garante que o token é do canal de cortes: nunca posta no canal errado."""
    esperado = cfg["canal"]["youtube_id"]
    try:
        meu = api(token, "GET", "channels", {"part": "id,snippet", "mine": "true"})
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"não consegui ler o canal do token ({e.code}). O token precisa do escopo "
                           "https://www.googleapis.com/auth/youtube (veja o README).") from e
    ids = [i["id"] for i in meu.get("items", [])]
    if esperado not in ids:
        nomes = ", ".join(i["snippet"]["title"] for i in meu.get("items", [])) or "nenhum"
        raise RuntimeError(f"o token é do canal {nomes} ({', '.join(ids)}), não do {esperado}. "
                           "Gere o refresh token escolhendo o canal de cortes.")


ROTULO_VIS = {"privado": "privado", "nao_listado": "não listado", "agendado": "agendado", "publico": "público"}


def modo_postagem(cfg):
    """postagem.visibilidade: privado (você publica no Studio), nao_listado, agendado (público nos horários)
    ou publico (na hora). Sem a chave, vale o antigo modo_teste (true = nao_listado, false = agendado)."""
    post = cfg.get("postagem", {})
    v = str(post.get("visibilidade", "")).strip().lower().replace("ã", "a").replace("ú", "u").replace(" ", "_")
    if v in ROTULO_VIS:
        return v
    return "nao_listado" if post.get("modo_teste", True) else "agendado"


def enviar_video(token, caminho, meta, cfg, publicar_em, agora=False):
    modo = "publico" if agora else modo_postagem(cfg)
    if modo == "publico":
        status = {"privacyStatus": "public"}
    elif modo == "privado":
        status = {"privacyStatus": "private"}
    elif modo == "nao_listado":
        status = {"privacyStatus": "unlisted"}
    elif publicar_em:
        status = {"privacyStatus": "private",
                  "publishAt": publicar_em.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    else:
        status = {"privacyStatus": "public"}
    status["selfDeclaredMadeForKids"] = False
    corpo = {"snippet": {"title": meta["titulo"][:100], "description": meta["descricao"][:5000],
                         "tags": meta.get("tags", []), "categoryId": str(cfg["postagem"].get("categoria", "22")),
                         "defaultLanguage": "pt-BR", "defaultAudioLanguage": "pt-BR"},
             "status": status}
    tamanho = Path(caminho).stat().st_size
    _, cab, _ = _yt_req("https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                        "POST", json.dumps(corpo).encode(),
                        {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                         "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(tamanho)})
    destino = cab.get("Location") or cab.get("location")
    _, _, r = _yt_req(destino, "PUT", Path(caminho).read_bytes(),
                      {"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, timeout=900)
    return json.loads(r)["id"]


def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-300:])
    return r.stdout.strip()


def horario(data, hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return dt.datetime.fromisoformat(data).replace(hour=h, minute=m, tzinfo=TZ)


def postar(cfg):
    post = cfg["postagem"]
    if not post.get("ativa"):
        log("Postagem desligada no config-cortes.yml.")
        return
    token = token_youtube()
    if not token:
        log("Sem os secrets YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN: os vídeos ficam só no artefato.")
        return
    conferir_canal(token, cfg)
    prod = ler_json(ARQ_PROD, {"cortes": []})
    agora = dt.datetime.now(TZ)
    for arq in sorted(DIR_ROT.glob("*.json")):
        rot = ler_json(arq, {}) or {}
        enviados = []
        for i, c in enumerate(rot.get("cortes", []), 1):
            if not c.get("renderizado") or c.get("youtube_id"):
                continue
            pasta = DIR_SAIDA / rot["data"] / f"{i}"
            if not (pasta / "video.mp4").exists():
                continue
            hs = post.get("horarios") or ["18:00"]
            quando = horario(rot["data"], hs[min(i - 1, len(hs) - 1)])
            while quando < agora + dt.timedelta(minutes=20):
                quando += dt.timedelta(days=1)
            try:
                vid = enviar_video(token, pasta / "video.mp4", ler_json(pasta / "meta.json"), cfg, quando,
                                   agora=bool(rot.get("publicar_agora")))
            except (urllib.error.HTTPError, urllib.error.URLError, KeyError) as e:
                det = e.read()[:300] if isinstance(e, urllib.error.HTTPError) else e
                log(f"{rot['data']} corte {i}: envio falhou ({det}); tenta de novo na próxima execução.")
                continue
            modo = "publico" if rot.get("publicar_agora") else modo_postagem(cfg)
            no_ar = quando if modo == "agendado" else agora
            c.update({"youtube_id": vid, "youtube": f"https://youtube.com/shorts/{vid}",
                      "no_ar": no_ar.isoformat(timespec="minutes"), "visibilidade": ROTULO_VIS[modo]})
            prod.setdefault("cortes", []).append({
                "data": rot["data"], "video_id": c["video_id"], "ini": c["ini"], "fim": c["fim"],
                "fonte": c["fonte"], "titulo": c["titulo"], "youtube_id": vid, "no_ar": c["no_ar"]})
            salvar_json(arq, rot)
            salvar_json(ARQ_PROD, prod)
            enviados.append(c)
            log(f"{rot['data']} corte {i}: https://youtube.com/shorts/{vid} — {c['visibilidade']}"
                + (f", público em {quando.strftime('%d/%m %H:%M')}" if modo == "agendado" else ""))
        if enviados and os.environ.get("GH_TOKEN"):
            modo = modo_postagem(cfg)
            intro = {
                "privado": " como **privados**: confira no YouTube Studio e mude para público os que aprovar.",
                "nao_listado": " como **não listados**: assista e publique os que aprovar.",
                "agendado": " e agendados como públicos.",
                "publico": " e já estão públicos.",
            }[modo]
            corpo = ("Cortes enviados ao YouTube" + intro + "\n\n" +
                     "\n".join(f"- **{c['titulo']}** — {c['youtube']} ({c['fonte']}, {hms(c['ini'])}–{hms(c['fim'])})"
                               + (f" · no ar {c['no_ar'][11:16]}" if modo == "agendado" else "") for c in enviados)
                     + "\n\nEditar no Studio: https://studio.youtube.com/channel/" + cfg["canal"]["youtube_id"]
                     + "/videos/short")
            try:
                gh("issue", "create", "--repo", REPO, "--title", f"✂️ Cortes de {rot['data']}", "--body", corpo)
            except RuntimeError as e:
                log(f"Issue não criada ({e}).")


def publicar(cfg, ids):
    """Torna públicos cortes já enviados (por exemplo, os que subiram como não listados no modo teste)."""
    token = token_youtube()
    if not token:
        sys.exit("Sem os secrets do YouTube.")
    conferir_canal(token, cfg)
    alvo = {i.strip() for i in ids.split(",") if i.strip()}
    for arq in sorted(DIR_ROT.glob("*.json")):
        rot = ler_json(arq, {}) or {}
        mudou = False
        for c in rot.get("cortes", []):
            vid = c.get("youtube_id")
            if not vid or (alvo != {"todos"} and vid not in alvo) or c.get("visibilidade") == "público":
                continue
            atual = api(token, "GET", "videos", {"part": "status", "id": vid}).get("items", [])
            if not atual:
                log(f"{vid}: não encontrado no canal.")
                continue
            st = atual[0]["status"]
            novo = {k: st[k] for k in ("embeddable", "license", "publicStatsViewable",
                                       "selfDeclaredMadeForKids", "containsSyntheticMedia") if k in st}
            novo["privacyStatus"] = "public"
            try:
                api(token, "PUT", "videos", {"part": "status"}, {"id": vid, "status": novo})
            except urllib.error.HTTPError as e:
                log(f"{vid}: não publiquei ({e.code}: {e.read()[:200]!r}).")
                continue
            c["visibilidade"] = "público"
            c["no_ar"] = dt.datetime.now(TZ).isoformat(timespec="minutes")
            mudou = True
            log(f"Público: https://youtube.com/shorts/{vid} — {c.get('titulo', '')}")
        if mudou:
            salvar_json(arq, rot)


def configurar_canal(cfg):
    token = token_youtube()
    if not token:
        sys.exit("Sem os secrets do YouTube.")
    conferir_canal(token, cfg)
    can = cfg["canal"]
    atual = api(token, "GET", "channels", {"part": "brandingSettings,contentDetails", "id": can["youtube_id"]})["items"][0]
    marca = atual.get("brandingSettings", {})
    canal = marca.setdefault("channel", {})
    canal["description"] = can["descricao"].strip()
    canal["keywords"] = " ".join(f'"{k}"' if " " in k else k for k in can.get("palavras_chave", []))
    canal["defaultLanguage"] = "pt"
    canal["country"] = "BR"
    try:
        api(token, "PUT", "channels", {"part": "brandingSettings"},
            {"id": can["youtube_id"], "brandingSettings": {"channel": canal}})
        log("Descrição e palavras-chave do canal atualizadas.")
    except urllib.error.HTTPError as e:
        log(f"Descrição não atualizada ({e.code}: {e.read()[:300]!r}).")
    if not can.get("privatizar_antigos"):
        return
    corte = dt.datetime.fromisoformat(can.get("antigos_antes_de", HOJE)).replace(tzinfo=TZ)
    uploads = atual["contentDetails"]["relatedPlaylists"]["uploads"]
    nossos = {c["youtube_id"] for c in (ler_json(ARQ_PROD, {"cortes": []}) or {}).get("cortes", [])}
    pagina, mudados = None, 0
    while True:
        p = {"part": "contentDetails", "playlistId": uploads, "maxResults": 50, **({"pageToken": pagina} if pagina else {})}
        lst = api(token, "GET", "playlistItems", p)
        ids = [it["contentDetails"]["videoId"] for it in lst.get("items", [])]
        if ids:
            vids = api(token, "GET", "videos", {"part": "status,snippet", "id": ",".join(ids)})
            for v in vids.get("items", []):
                pub = dt.datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))
                st = v["status"]
                if v["id"] in nossos or pub >= corte or st.get("privacyStatus") == "private":
                    continue
                novo = {k: st[k] for k in ("embeddable", "license", "publicStatsViewable",
                                           "selfDeclaredMadeForKids") if k in st}
                novo["privacyStatus"] = "private"
                try:
                    api(token, "PUT", "videos", {"part": "status"}, {"id": v["id"], "status": novo})
                    mudados += 1
                    log(f"Privado: {v['snippet']['title'][:70]}")
                except urllib.error.HTTPError as e:
                    log(f"Não mudei {v['id']} ({e.code}).")
        pagina = lst.get("nextPageToken")
        if not pagina:
            break
    log(f"Vídeos antigos tornados privados: {mudados}.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("comando", choices=["coletar", "exportar", "salvar", "renderizar", "postar", "canal", "publicar"])
    ap.add_argument("arquivo", nargs="?")
    ap.add_argument("--forcar", action="store_true")
    ap.add_argument("--agora", action="store_true", help="salvar: o roteiro vai ao ar público assim que renderizar")
    a = ap.parse_args()
    cfg = ler_cfg()
    if a.comando == "coletar":
        coletar(cfg)
    elif a.comando == "exportar":
        exportar(cfg)
    elif a.comando == "salvar":
        if not a.arquivo:
            sys.exit("Uso: cortes.py salvar .cortes/escolha.json")
        salvar(a.arquivo, cfg, a.forcar, a.agora)
    elif a.comando == "renderizar":
        renderizar(cfg)
    elif a.comando == "postar":
        postar(cfg)
    elif a.comando == "canal":
        configurar_canal(cfg)
    elif a.comando == "publicar":
        if not a.arquivo:
            sys.exit("Uso: cortes.py publicar <id1,id2,...|todos>")
        publicar(cfg, a.arquivo)


if __name__ == "__main__":
    main()
