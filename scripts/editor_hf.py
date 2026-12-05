"""Edição dos cortes com HyperFrames (HTML renderizado em vídeo, https://github.com/heygen-com/hyperframes).

O ffmpeg prepara só a imagem de base (fundo desfocado + vídeo no centro, com o áudio normalizado); o
HyperFrames desenha por cima, em HTML + GSAP, o que dá acabamento: gancho, contexto, crédito, legenda palavra
a palavra e o cartão final com o comentário narrado. Tudo fica dentro da área livre do Shorts (a interface do
app cobre o resto), conferido por `hyperframes check --safe-zone shorts` antes de renderizar.

Layout 1080×1920 (área livre do Shorts: y 288–1248; x 120–888, e só até 780 abaixo de y 840):
  y 300   marca do canal
  y 340   gancho (até 3 linhas)
  y 520   vídeo 16:9 (1080×608) com o contexto no canto e o crédito embaixo
  y 1140  legenda palavra a palavra (largura 660, para não ficar sob os botões da direita)
"""
import html
import json
import os
import shutil
import subprocess
from pathlib import Path

W, H, FPS = 1080, 1920, 30
Y_VIDEO = 520
SEGURA_X0, SEGURA_X1, SEGURA_X1_BAIXO = 120, 888, 780
LEG_BASE = 1226                      # borda de baixo da legenda (limite do Shorts: 1248; folga p/ o "pulo")
OURO = "#FFD700"
GSAP_CDN = "https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"
GSAP_TAG = '<script src="assets/gsap.min.js"></script>'


def cli():
    """Caminho do CLI do HyperFrames (instalado e fixado numa versão pelo workflow), ou None."""
    return os.environ.get("HYPERFRAMES_BIN") or shutil.which("hyperframes")


def _env():
    return {**os.environ, "HYPERFRAMES_NO_TELEMETRY": "1", "HYPERFRAMES_SKIP_SKILLS": "1",
            "HYPERFRAMES_NO_UPDATE_CHECK": "1", "CI": os.environ.get("CI", "1")}


def _e(s):
    return html.escape(str(s), quote=True)


def _cor_ass(ass, padrao):
    """&HAABBGGRR (ASS) → #RRGGBB."""
    try:
        v = ass.strip().upper().replace("&H", "").rjust(8, "0")
        return f"#{v[6:8]}{v[4:6]}{v[2:4]}"
    except Exception:  # noqa: BLE001
        return padrao


def _quebrar(texto, limite):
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


def _tam(texto, largura, base, minimo, fator=0.72):
    """Tamanho de fonte que cabe na largura (Inter pesada em maiúsculas ≈ 0,72 em por caractere)."""
    n = max(len(texto), 1)
    return int(max(minimo, min(base, largura / (n * fator))) // 2 * 2)


def grupos_legenda(palavras, dur, por_tela):
    """Grupos de até `por_tela` palavras; quebra também em pausa ≥ 0,15 s ou fim de frase."""
    grupos, atual = [], []
    for k, (a, b, w) in enumerate(palavras):
        if a >= dur:
            break
        atual.append((max(0.0, a), min(b, dur), w))
        fim_frase = w.rstrip().endswith((".", "!", "?", "…"))
        pausa = k + 1 < len(palavras) and palavras[k + 1][0] - b >= 0.15
        if len(atual) >= por_tela or fim_frase or pausa:
            grupos.append(atual)
            atual = []
    if atual:
        grupos.append(atual)
    saida = []
    for i, g in enumerate(grupos):
        ini = max(0.12, g[0][0] - 0.05) if i == 0 else g[0][0]
        prox = grupos[i + 1][0][0] if i + 1 < len(grupos) else dur
        fim = (min(dur, max(g[-1][1] + 0.25, ini + 0.3), prox - 0.04) if i + 1 < len(grupos)
               else min(dur, g[-1][1] + 0.6))
        if fim - ini >= 0.15:
            saida.append({"ini": round(ini, 3), "fim": round(fim, 3),
                          "palavras": [{"ini": round(a, 3), "fim": round(b, 3), "texto": w} for a, b, w in g]})
    return saida


def linhas_gancho(texto):
    """1 linha se couber; senão as 2 linhas mais equilibradas (nunca 3: o gancho tem de caber acima do vídeo)."""
    palavras = texto.split()
    if len(texto) <= 16 or len(palavras) < 2:
        return [texto]
    melhor = None
    for k in range(1, len(palavras)):
        a, b = " ".join(palavras[:k]), " ".join(palavras[k:])
        custo = max(len(a), len(b))
        if melhor is None or custo < melhor[0]:
            melhor = (custo, [a, b])
    return melhor[1]


def _cartelas(c, cfg, dur, h_video):
    marca = _e(cfg["canal"]["nome"].upper())
    linhas = linhas_gancho(c["gancho"].upper())
    largura = SEGURA_X1 - SEGURA_X0
    altura = Y_VIDEO - 346 - 30            # do topo do gancho até a barra dourada, acima do vídeo
    tg = int(min(min(_tam(l, largura, 84, 40) for l in linhas), altura / (1.08 * len(linhas))) // 2 * 2)
    gancho = "".join(f'<span class="g-linha">{_e(l)}</span>' for l in linhas)
    ctx = _e(c.get("contexto", ""))
    cred = _e(f"Fonte: {c.get('canal') or c.get('fonte', '')} · link na descrição")
    y_ctx = Y_VIDEO + 20
    y_cred = Y_VIDEO + h_video - 58
    sai_ctx = min(4.6, max(1.0, dur - 0.4))
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    #cart-scrim-topo {{ position: absolute; left: 0; width: {W}px; top: 240px; height: {Y_VIDEO - 240}px;
      background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,.62) 22%, rgba(0,0,0,.62) 82%, rgba(0,0,0,0) 100%); }}
    #cart-scrim-base {{ position: absolute; left: 0; width: {W}px; top: {Y_VIDEO + h_video - 20}px;
      height: {LEG_BASE + 60 - (Y_VIDEO + h_video - 20)}px;
      background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,.6) 25%, rgba(0,0,0,.6) 80%, rgba(0,0,0,0) 100%); }}
    #cart-marca {{ position: absolute; left: {SEGURA_X0}px; width: {largura}px; top: 300px; text-align: center;
      font-weight: 900; font-size: 30px; letter-spacing: 6px; color: {OURO}; }}
    #cart-gancho {{ position: absolute; left: {SEGURA_X0}px; width: {largura}px; top: 346px; text-align: center;
      font-weight: 900; font-size: {tg}px; line-height: 1.08; color: #fff;
      text-shadow: 0 4px 0 rgba(0,0,0,.55), 0 0 22px rgba(0,0,0,.45); }}
    #cart-gancho .g-linha {{ display: block; }}
    #cart-barra {{ position: absolute; left: 470px; width: 140px; height: 6px; border-radius: 3px;
      top: {346 + int(tg * 1.08 * len(linhas)) + 14}px; background: {OURO}; transform-origin: 50% 50%; }}
    #cart-contexto {{ position: absolute; left: 140px; top: {y_ctx}px; max-width: 600px; padding: 12px 20px;
      border-radius: 14px; background: rgba(15,16,22,.80); color: #f2f2f2; font-weight: 700; font-size: 30px;
      line-height: 1.2; opacity: 0; }}
    #cart-credito {{ position: absolute; left: 140px; top: {y_cred}px; max-width: 640px; padding: 6px 14px;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
      border-radius: 10px; background: rgba(0,0,0,.45); color: rgba(255,255,255,.9); font-weight: 400;
      font-size: 28px; }}
  </style>
  <div id="root" data-composition-id="cartelas" data-width="{W}" data-height="{H}">
    <div id="cart-scrim-topo" data-layout-ignore></div>
    <div id="cart-scrim-base" data-layout-ignore></div>
    <div id="cart-marca">{marca}</div>
    <div id="cart-gancho">{gancho}</div>
    <div id="cart-barra"></div>
    <div id="cart-contexto">{ctx}</div>
    <div id="cart-credito">{cred}</div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    tl.fromTo("#cart-gancho", {{ scale: 1.12 }}, {{ scale: 1, duration: 0.35, ease: "power3.out" }}, 0);
    tl.fromTo("#cart-barra", {{ scaleX: 0 }}, {{ scaleX: 1, duration: 0.5, ease: "power2.out" }}, 0.15);
    tl.fromTo("#cart-contexto", {{ opacity: 0, x: -24 }}, {{ opacity: 1, x: 0, duration: 0.4, ease: "power2.out" }}, 0.3);
    tl.to("#cart-contexto", {{ opacity: 0, duration: 0.35, ease: "power2.in" }}, {sai_ctx:.2f});
    tl.to("#cart-barra", {{ scaleX: 0.55, duration: {max(0.5, dur - 0.7):.2f}, ease: "none" }}, 0.7);
    window.__timelines["cartelas"] = tl;
  </script>
</template>
"""


def _legendas(grupos, cfg):
    leg = cfg.get("legenda", {})
    branco = _cor_ass(leg.get("cor", "&H00FFFFFF"), "#FFFFFF")
    ouro = _cor_ass(leg.get("destaque", "&H0000D7FF"), OURO)
    largura = SEGURA_X1_BAIXO - SEGURA_X0
    blocos, js = [], []
    for i, g in enumerate(grupos):
        texto = " ".join(p["texto"].upper() for p in g["palavras"])
        tam = _tam(texto, largura / 1.08, 78, 44)
        spans = " ".join(f'<span id="lg{i}w{j}" class="w">{_e(p["texto"].upper())}</span>'
                         for j, p in enumerate(g["palavras"]))
        blocos.append(f'<div id="lg{i}" class="grupo" style="font-size:{tam}px">{spans}</div>')
        a, b = g["ini"], g["fim"]
        js.append(f'tl.set("#lg{i}", {{ visibility: "visible" }}, {a});')
        entra = round(min(0.12, (b - a) / 3), 3)
        js.append(f'tl.fromTo("#lg{i}", {{ opacity: 0, y: 14 }}, {{ opacity: 1, y: 0, duration: {entra}, ease: "power2.out" }}, {a});')
        for j, p in enumerate(g["palavras"]):
            fim_w = g["palavras"][j + 1]["ini"] if j + 1 < len(g["palavras"]) else b
            t0 = max(a, p["ini"])
            fim_w = max(fim_w, t0 + 0.02)
            pulo = round(min(0.08, (fim_w - t0) * 0.7), 3)
            js.append(f'tl.set("#lg{i}w{j}", {{ color: "{ouro}" }}, {t0});')
            if pulo >= 0.02:
                js.append(f'tl.fromTo("#lg{i}w{j}", {{ scale: 1 }}, {{ scale: 1.08, duration: {pulo}, ease: "power2.out" }}, {t0});')
            if fim_w < b:
                js.append(f'tl.set("#lg{i}w{j}", {{ color: "{branco}", scale: 1 }}, {round(fim_w, 3)});')
        saida = round(min(0.1, max(0.02, (b - a) / 4)), 3)
        js.append(f'tl.to("#lg{i}", {{ opacity: 0, duration: {saida}, ease: "power2.in" }}, {max(a + entra, b - saida):.3f});')
        js.append(f'tl.set("#lg{i}", {{ opacity: 0, visibility: "hidden" }}, {b});')
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    .grupo {{ position: absolute; left: {SEGURA_X0}px; width: {largura}px; bottom: {H - LEG_BASE}px;
      text-align: center; font-weight: 900; line-height: 1.1; color: {branco}; opacity: 0; visibility: hidden;
      white-space: nowrap;
      overflow: visible; text-shadow: 0 5px 0 rgba(0,0,0,.65), 0 0 18px rgba(0,0,0,.55); }}
    .grupo .w {{ display: inline-block; }}
    .grupo .w + .w {{ margin-left: .16em; }}
  </style>
  <div id="root" data-composition-id="legendas" data-width="{W}" data-height="{H}">
    {chr(10).join('    ' + b for b in blocos).strip()}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    {chr(10).join('    ' + l for l in js).strip()}
    window.__timelines["legendas"] = tl;
  </script>
</template>
"""


def _comentario(texto, cfg, d_com):
    largura = SEGURA_X1 - SEGURA_X0
    linhas = _quebrar(texto, 24)
    tam = min(_tam(l, largura, 62, 40, 0.6) for l in linhas)
    corpo = "".join(f'<span class="c-linha">{_e(l)}</span>' for l in linhas)
    siga = _e(f"SIGA {cfg['canal']['handle'].upper()}")
    marca = _e(cfg["canal"]["nome"].upper())
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    #com-fundo {{ position: absolute; inset: 0; background: radial-gradient(120% 80% at 50% 35%, #1d1d26 0%, #101014 60%, #08080b 100%); }}
    #com-marca {{ position: absolute; left: {SEGURA_X0}px; width: {largura}px; top: 420px; text-align: center;
      font-weight: 900; font-size: 34px; letter-spacing: 8px; color: {OURO}; }}
    #com-texto {{ position: absolute; left: {SEGURA_X0}px; width: {largura}px; top: 560px; text-align: center;
      font-weight: 700; font-size: {tam}px; line-height: 1.22; color: #fff; }}
    #com-texto .c-linha {{ display: block; }}
    #com-siga {{ position: absolute; left: 290px; width: 500px; top: 1120px; padding: 18px 0; text-align: center;
      border-radius: 999px; background: {OURO}; color: #111; font-weight: 900; font-size: 34px; }}
  </style>
  <div id="root" data-composition-id="comentario" data-width="{W}" data-height="{H}">
    <div id="com-fundo"></div>
    <div id="com-marca">{marca}</div>
    <div id="com-texto">{corpo}</div>
    <div id="com-siga">{siga}</div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    tl.fromTo("#com-marca", {{ opacity: 0, y: -16 }}, {{ opacity: 1, y: 0, duration: 0.35, ease: "power2.out" }}, 0);
    tl.fromTo("#com-texto .c-linha", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.35, ease: "power3.out", stagger: 0.12 }}, 0.1);
    tl.fromTo("#com-siga", {{ opacity: 0, scale: 0.86 }}, {{ opacity: 1, scale: 1, duration: 0.4, ease: "back.out(2)" }}, {max(0.5, d_com * 0.45):.2f});
    window.__timelines["comentario"] = tl;
  </script>
</template>
"""


def montar_projeto(pasta, c, cfg, base_mp4, dur, palavras, h_video, mp3=None, d_com=0.0, d_voz=0.0):
    """Escreve o projeto HyperFrames (index.html + cenas) em `pasta` e devolve a duração total."""
    if pasta.exists():
        shutil.rmtree(pasta)
    (pasta / "assets").mkdir(parents=True)
    (pasta / "compositions").mkdir()
    shutil.copy(base_mp4, pasta / "assets" / "base.mp4")
    gsap = os.environ.get("GSAP_JS", "")
    if gsap and Path(gsap).is_file():
        shutil.copy(gsap, pasta / "assets" / "gsap.min.js")
        tag = GSAP_TAG
    else:
        tag = f'<script src="{GSAP_CDN}"></script>'
    tem_com = bool(mp3) and d_com > 0
    if tem_com:
        shutil.copy(mp3, pasta / "assets" / "comentario.mp3")
    total = round(dur + (d_com if tem_com else 0.0), 3)
    grupos = grupos_legenda(palavras, dur, int(cfg.get("legenda", {}).get("palavras_por_tela", 3)))
    (pasta / "compositions" / "cartelas.html").write_text(
        _cartelas(c, cfg, dur, h_video).replace("{GSAP}", tag), encoding="utf-8")
    (pasta / "compositions" / "legendas.html").write_text(
        _legendas(grupos, cfg).replace("{GSAP}", tag), encoding="utf-8")
    host = 'data-width="{w}" data-height="{h}"'.format(w=W, h=H)
    partes = [
        f'<video id="corte" class="clip" data-start="0" data-duration="{dur}" data-track-index="0" '
        f'src="assets/base.mp4" data-has-audio="true" playsinline '
        f'style="position:absolute;left:0;top:0;width:{W}px;height:{H}px;object-fit:contain;z-index:1"></video>',
        f'<div id="cartelas" data-composition-id="cartelas" data-composition-src="compositions/cartelas.html" '
        f'data-start="0" data-duration="{dur}" data-track-index="1" data-track-kind="graphics" {host} '
        f'style="z-index:2"></div>',
        f'<div id="legendas" data-composition-id="legendas" data-composition-src="compositions/legendas.html" '
        f'data-start="0" data-duration="{dur}" data-track-index="2" data-track-kind="captions" {host} '
        f'style="z-index:3"></div>',
    ]
    if tem_com:
        (pasta / "compositions" / "comentario.html").write_text(
            _comentario(c["comentario"], cfg, d_com).replace("{GSAP}", tag), encoding="utf-8")
        partes += [
            f'<div id="comentario" data-composition-id="comentario" data-composition-src="compositions/comentario.html" '
            f'data-start="{dur}" data-duration="{d_com}" data-track-index="0" data-track-kind="graphics" {host} '
            f'style="z-index:4"></div>',
            f'<audio id="voz" class="clip" data-start="{dur}" data-duration="{round(d_voz or d_com, 3)}" '
            f'data-track-index="3" '
            f'src="assets/comentario.mp3" data-volume="1"></audio>',
        ]
    corpo = "\n      ".join(partes)
    gsap_tag = tag
    (pasta / "index.html").write_text(f"""<!doctype html>
<html lang="pt-BR">
  <head><meta charset="utf-8"><title>{_e(c.get('titulo', 'Corte'))}</title>
    {gsap_tag}</head>
  <body style="margin:0;background:#000">
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" {host}>
      {corpo}
    </div>
    <script>
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
  </body>
</html>
""", encoding="utf-8")
    (pasta / "grupos.json").write_text(json.dumps(grupos, ensure_ascii=False, indent=1), encoding="utf-8")
    return total


def checar(pasta, log):
    """`hyperframes check`: devolve a lista de erros (avisos só vão para o log)."""
    p = subprocess.run([cli(), "check", "--json", "--safe-zone", "shorts"], cwd=pasta, env=_env(),
                       capture_output=True, text=True, timeout=600)
    try:
        dados = json.loads(p.stdout[p.stdout.find("{"):])
    except Exception:  # noqa: BLE001
        return [] if p.returncode == 0 else [f"check falhou: {(p.stderr or p.stdout)[-400:]}"]
    erros, avisos = [], []

    def andar(x):
        if isinstance(x, dict):
            sev = str(x.get("severity") or x.get("level") or "").lower()
            if sev and (x.get("rule") or x.get("code") or x.get("message")):
                txt = f"{x.get('rule') or x.get('code')}: {x.get('message') or ''}".strip()
                (erros if sev == "error" else avisos).append(txt)
            for v in x.values():
                andar(v)
        elif isinstance(x, list):
            for v in x:
                andar(v)
    andar(dados)
    for a in sorted(set(avisos))[:12]:
        log(f"  HyperFrames aviso: {a[:200]}")
    if dados.get("ok") is False and not erros:
        erros.append("check reprovou sem detalhar")
    return sorted(set(erros))


def renderizar(pasta, destino, qualidade="delivery"):
    tmp = destino.with_name(destino.stem + ".parcial.mp4")
    tmp.unlink(missing_ok=True)
    p = subprocess.run([cli(), "render", "--quality", qualidade, "-o", str(tmp.resolve())], cwd=pasta, env=_env(),
                       capture_output=True, text=True, timeout=3600)
    if p.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 10_000:
        raise RuntimeError(f"render do HyperFrames falhou: {(p.stderr or p.stdout)[-600:]}")
    tmp.replace(destino)
    return destino
