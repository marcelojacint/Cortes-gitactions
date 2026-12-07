"""Edição dos vídeos longos (16:9) com HyperFrames: fundo escuro em movimento lento, abertura com o texto da capa,
cartão de capítulo, a frase-chave de cada bloco animada palavra a palavra, legenda embaixo com a palavra falada em
dourado, barra de progresso e encerramento com o pedido de inscrição (espaço livre para a tela final do YouTube).

Se o HyperFrames falhar, `render_ffmpeg` faz o mesmo vídeo de forma mais simples (fundo fixo + legenda ASS).

Layout 1920×1080:
  y  64   marca do canal (canto)
  y 250–700  cartão de capítulo / frase-chave (centro, até 3 linhas)
  y 905   legenda (até 2 linhas, centro)
  y 1072  barra de progresso
"""
import html
import json
import os
import shutil
import subprocess
from pathlib import Path

import editor_hf

W, H = 1920, 1080
OURO = "#FFD700"
INICIO_NARR = 1.2          # a narração começa com a abertura já na tela
ABERTURA = 6.5             # duração do cartão de abertura (capa + título)
ENCERRAMENTO = 12.0        # cartão final, sem narração: espaço para a tela final do YouTube
CARTAO_CAP = 2.8           # cartão de capítulo antes da frase
LARG_TEXTO = 1500


def _e(s):
    return html.escape(str(s), quote=True)


def total_video(dur_narr):
    return round(INICIO_NARR + dur_narr + 1.0 + ENCERRAMENTO, 3)


def _tam(texto, largura, base, minimo, fator=0.56):
    n = max(len(texto), 1)
    return int(max(minimo, min(base, largura / (n * fator))) // 2 * 2)


def linhas_equilibradas(texto, max_linhas, limite):
    """Quebra em até `max_linhas` linhas de tamanho parecido (nenhuma passa de `limite` se der)."""
    palavras = texto.split()
    if len(texto) <= limite or len(palavras) < 2:
        return [texto]
    for n in range(2, max_linhas + 1):
        alvo = len(texto) / n
        linhas, atual = [], ""
        for p in palavras:
            if atual and len(atual) + 1 + len(p) > max(alvo * 1.18, 8) and len(linhas) < n - 1:
                linhas.append(atual)
                atual = p
            else:
                atual = f"{atual} {p}".strip()
        linhas.append(atual)
        if max(len(l) for l in linhas) <= limite or n == max_linhas:
            return linhas
    return [texto]


def tempos_blocos(blocos, dur_narr):
    """Início e fim (no tempo do vídeo) da frase de cada bloco e do cartão de capítulo."""
    saida, n_cap = [], 0
    for i, b in enumerate(blocos):
        a = INICIO_NARR + b["ini"]
        z = INICIO_NARR + (blocos[i + 1]["ini"] if i + 1 < len(blocos) else dur_narr + 0.6)
        cap = None
        if b.get("capitulo"):
            n_cap += 1
            if z - a >= CARTAO_CAP + 4:
                cap = {"n": n_cap, "titulo": b["capitulo"], "ini": max(a, ABERTURA), "fim": max(a, ABERTURA) + CARTAO_CAP}
        ini_f = max(a + (CARTAO_CAP if cap else 0.0), ABERTURA + 0.2)
        fim_f = z - 0.35
        saida.append({"cap": cap, "frase": b["frase"], "ini": round(ini_f, 3), "fim": round(max(fim_f, ini_f + 0.8), 3)})
    return saida


# ───────────────────────────── composições ─────────────────────────────

def _fundo(total, dur_narr, cfg, miniatura=False):
    marca = _e(cfg["canal"]["nome"].upper())
    ciclo = 46.0
    rep = max(1, int(total // ciclo) + 1)
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; overflow: hidden; font-family: "Inter", sans-serif; }}
    #fd-base {{ position: absolute; inset: 0;
      background: radial-gradient(120% 95% at 50% 38%, #1c1c25 0%, #101016 52%, #060608 100%); }}
    .fd-luz {{ position: absolute; width: 1300px; height: 1300px; border-radius: 50%;
      background: radial-gradient(circle at 50% 50%, rgba(255,196,70,.16) 0%, rgba(255,196,70,.06) 35%, rgba(255,196,70,0) 68%); }}
    #fd-luz1 {{ left: -420px; top: -520px; }}
    #fd-luz2 {{ left: 1040px; top: 260px;
      background: radial-gradient(circle at 50% 50%, rgba(120,140,255,.10) 0%, rgba(120,140,255,.04) 35%, rgba(120,140,255,0) 68%); }}
    #fd-vinheta {{ position: absolute; inset: 0;
      background: radial-gradient(130% 110% at 50% 45%, rgba(0,0,0,0) 55%, rgba(0,0,0,.55) 100%); }}
    #fd-marca {{ position: absolute; left: 100px; top: 66px; font-weight: 900; font-size: 24px; letter-spacing: 6px;
      color: {OURO}; opacity: 0; }}
    #fd-trilho {{ position: absolute; left: 0; bottom: 0; width: {W}px; height: 6px; background: rgba(255,255,255,.08); }}
    #fd-progresso {{ position: absolute; left: 0; bottom: 0; width: {W}px; height: 6px; background: {OURO};
      transform-origin: 0 50%; transform: scaleX(0); }}
  </style>
  <div id="root" data-composition-id="fundo" data-width="{W}" data-height="{H}">
    <div id="fd-base" data-layout-ignore></div>
    <div id="fd-luz1" class="fd-luz" data-layout-ignore></div>
    <div id="fd-luz2" class="fd-luz" data-layout-ignore></div>
    <div id="fd-vinheta" data-layout-ignore></div>
    <div id="fd-marca">{marca}</div>
    <div id="fd-trilho" data-layout-ignore></div>
    <div id="fd-progresso" data-layout-ignore></div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    tl.to("#fd-luz1", {{ x: 520, y: 260, duration: {ciclo / 2:.1f}, ease: "sine.inOut", yoyo: true, repeat: {rep * 2 - 1} }}, 0);
    tl.to("#fd-luz2", {{ x: -560, y: -220, duration: {ciclo / 2 + 7:.1f}, ease: "sine.inOut", yoyo: true, repeat: {rep * 2 - 1} }}, 0);
    {"" if miniatura else _tweens_fundo(dur_narr)}
    window.__timelines["fundo"] = tl;
  </script>
</template>
"""


def _tweens_fundo(dur_narr):
    return "\n    ".join([
        f'tl.fromTo("#fd-progresso", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {INICIO_NARR + dur_narr:.2f}, ease: "none" }}, 0);',
        f'tl.to("#fd-marca", {{ opacity: .75, duration: 0.6 }}, {ABERTURA:.2f});',
        f'tl.to("#fd-progresso, #fd-trilho, #fd-marca", {{ opacity: 0, duration: 0.6 }}, {INICIO_NARR + dur_narr + 0.4:.2f});'])


def _abertura(rot, cfg, miniatura=False):
    """Cartão de abertura; com `miniatura`, a mesma arte sem o título e com a capa maior (vira a miniatura)."""
    marca = _e(cfg["canal"]["nome"].upper())
    linhas = linhas_equilibradas(rot["capa"].upper(), 2, 18 if not miniatura else 14)
    teto = 300 if not miniatura else 420
    tam = int(min(min(_tam(l, 1640, 150 if not miniatura else 210, 84, 0.66) for l in linhas), teto / len(linhas)) // 2 * 2)
    capa = "".join(f'<span class="ab-linha">{_e(l)}</span>' for l in linhas)
    titulo = "" if miniatura else _e(rot["titulo"])
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    #ab-marca {{ position: absolute; left: 0; width: {W}px; top: 250px; text-align: center; font-weight: 900;
      font-size: 34px; letter-spacing: 12px; color: {OURO}; }}
    #ab-capa {{ position: absolute; left: 140px; width: {W - 280}px; top: 330px; text-align: center; font-weight: 900;
      font-size: {tam}px; line-height: 1.04; color: #fff; text-shadow: 0 6px 0 rgba(0,0,0,.5), 0 0 40px rgba(0,0,0,.5); }}
    #ab-capa .ab-linha {{ display: block; }}
    #ab-barra {{ position: absolute; left: {W // 2 - 120}px; width: 240px; height: 8px; border-radius: 4px;
      top: {330 + int(tam * 1.04 * len(linhas)) + 34}px; background: {OURO}; transform-origin: 50% 50%; }}
    #ab-titulo {{ position: absolute; left: 260px; width: {W - 520}px; top: {330 + int(tam * 1.04 * len(linhas)) + 78}px;
      text-align: center; font-weight: 500; font-size: 40px; line-height: 1.25; color: rgba(255,255,255,.86); }}
  </style>
  <div id="root" data-composition-id="abertura" data-width="{W}" data-height="{H}">
    <div id="ab-marca">{marca}</div>
    <div id="ab-capa">{capa}</div>
    <div id="ab-barra"></div>
    <div id="ab-titulo">{titulo}</div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    tl.fromTo("#ab-marca", {{ opacity: 0, y: -18 }}, {{ opacity: 1, y: 0, duration: 0.6, ease: "power2.out" }}, 0.1);
    tl.fromTo("#ab-capa .ab-linha", {{ opacity: 0, y: 40, scale: 1.06 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.7, ease: "power3.out", stagger: 0.18 }}, 0.3);
    tl.fromTo("#ab-barra", {{ scaleX: 0 }}, {{ scaleX: 1, duration: 0.7, ease: "power2.out" }}, 0.9);
    tl.fromTo("#ab-titulo", {{ opacity: 0, y: 20 }}, {{ opacity: 1, y: 0, duration: 0.6, ease: "power2.out" }}, 1.2);
    tl.to("#root > div", {{ opacity: 0, y: -20, duration: 0.6, ease: "power2.in", stagger: 0.05 }}, {ABERTURA - 0.8:.2f});
    window.__timelines["abertura"] = tl;
  </script>
</template>
"""


def _frases(tempos):
    blocos, js = [], []
    for i, t in enumerate(tempos):
        if t["cap"]:
            c = t["cap"]
            blocos.append(f'<div id="cp{i}" class="cap"><div class="cap-n">CAPÍTULO {c["n"]}</div>'
                          f'<div class="cap-t">{_e(c["titulo"])}</div><div class="cap-barra"></div></div>')
            js += [f'tl.set("#cp{i}", {{ visibility: "visible" }}, {c["ini"]:.3f});',
                   f'tl.fromTo("#cp{i} .cap-n", {{ opacity: 0, y: -16 }}, {{ opacity: 1, y: 0, duration: 0.45, ease: "power2.out" }}, {c["ini"]:.3f});',
                   f'tl.fromTo("#cp{i} .cap-t", {{ opacity: 0, y: 30 }}, {{ opacity: 1, y: 0, duration: 0.6, ease: "power3.out" }}, {c["ini"] + 0.15:.3f});',
                   f'tl.fromTo("#cp{i} .cap-barra", {{ scaleX: 0 }}, {{ scaleX: 1, duration: 0.6, ease: "power2.out" }}, {c["ini"] + 0.35:.3f});',
                   f'tl.to("#cp{i}", {{ opacity: 0, duration: 0.4, ease: "power2.in" }}, {c["fim"] - 0.45:.3f});',
                   f'tl.set("#cp{i}", {{ visibility: "hidden" }}, {c["fim"]:.3f});']
        linhas = linhas_equilibradas(t["frase"], 3, 30)
        tam = int(min(min(_tam(l, LARG_TEXTO, 92, 56) for l in linhas), 380 / (1.18 * len(linhas))) // 2 * 2)
        spans = "".join('<span class="fl">' + " ".join(f'<span class="w">{_e(p)}</span>' for p in l.split()) + "</span>"
                        for l in linhas)
        top = 470 - int(tam * 1.18 * len(linhas)) // 2
        blocos.append(f'<div id="fr{i}" class="frase" style="font-size:{tam}px;top:{top}px">'
                      f'<div class="aspas">“</div>{spans}</div>')
        a, b = t["ini"], t["fim"]
        n_pal = len(t["frase"].split())
        stag = round(min(0.09, 0.9 / max(n_pal, 1)), 3)
        js += [f'tl.set("#fr{i}", {{ visibility: "visible" }}, {a:.3f});',
               f'tl.fromTo("#fr{i} .aspas", {{ opacity: 0, scale: 0.6 }}, {{ opacity: 1, scale: 1, duration: 0.5, ease: "back.out(2)" }}, {a:.3f});',
               f'tl.fromTo("#fr{i} .w", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.45, ease: "power3.out", stagger: {stag} }}, {a + 0.1:.3f});',
               f'tl.to("#fr{i}", {{ opacity: 0, y: -14, duration: 0.35, ease: "power2.in" }}, {max(a + 0.8, b - 0.35):.3f});',
               f'tl.set("#fr{i}", {{ visibility: "hidden" }}, {b:.3f});']
    corpo = "\n    ".join(blocos)
    codigo = "\n    ".join(js)
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    .cap, .frase {{ position: absolute; left: {(W - LARG_TEXTO) // 2}px; width: {LARG_TEXTO}px; text-align: center;
      visibility: hidden; }}
    .cap {{ top: 360px; }}
    .cap-n {{ font-weight: 900; font-size: 30px; letter-spacing: 10px; color: {OURO}; }}
    .cap-t {{ margin-top: 22px; font-weight: 900; font-size: 76px; line-height: 1.1; color: #fff; }}
    .cap-barra {{ margin: 30px auto 0; width: 180px; height: 6px; border-radius: 3px; background: {OURO};
      transform-origin: 50% 50%; }}
    .frase {{ font-weight: 800; line-height: 1.18; color: #fff; text-shadow: 0 4px 0 rgba(0,0,0,.45), 0 0 30px rgba(0,0,0,.4); }}
    .frase .fl {{ display: block; }}
    .frase .w {{ display: inline-block; }}
    .aspas {{ position: absolute; left: 50%; top: -1.05em; margin-left: -.3em; font-size: 1.5em; line-height: 1;
      font-weight: 900; color: {OURO}; opacity: 0; }}
  </style>
  <div id="root" data-composition-id="frases" data-width="{W}" data-height="{H}">
    {corpo}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    {codigo}
    window.__timelines["frases"] = tl;
  </script>
</template>
"""


def grupos_legenda(palavras, dur):
    """Grupos de até 8 palavras (uma linha e meia), quebrando em fim de frase ou pausa."""
    grupos, atual = [], []
    for k, (a, b, w) in enumerate(palavras):
        atual.append((a, b, w))
        fim_frase = w.rstrip().endswith((".", "!", "?", "…", ":", ";"))
        pausa = k + 1 < len(palavras) and palavras[k + 1][0] - b >= 0.35
        longo = len(" ".join(x[2] for x in atual)) >= 46
        if len(atual) >= 8 or fim_frase or pausa or longo:
            grupos.append(atual)
            atual = []
    if atual:
        grupos.append(atual)
    saida = []
    for i, g in enumerate(grupos):
        ini = g[0][0]
        prox = grupos[i + 1][0][0] if i + 1 < len(grupos) else dur + 0.6
        fim = min(prox - 0.03, max(g[-1][1] + 0.5, ini + 0.4))
        if fim - ini >= 0.15:
            saida.append({"ini": round(ini, 3), "fim": round(fim, 3),
                          "palavras": [{"ini": round(a, 3), "fim": round(b, 3), "texto": w} for a, b, w in g]})
    return saida


def _legendas(grupos):
    blocos, js = [], []
    for i, g in enumerate(grupos):
        spans = " ".join(f'<span id="l{i}w{j}" class="w">{_e(p["texto"])}</span>' for j, p in enumerate(g["palavras"]))
        blocos.append(f'<div id="l{i}" class="lg">{spans}</div>')
        a, b = INICIO_NARR + g["ini"], INICIO_NARR + g["fim"]
        js.append(f'tl.set("#l{i}", {{ visibility: "visible", opacity: 1 }}, {a:.3f});')
        for j, p in enumerate(g["palavras"]):
            t0 = max(a, INICIO_NARR + p["ini"])
            js.append(f'tl.set("#l{i}w{j}", {{ color: "{OURO}" }}, {t0:.3f});')
            fim_w = INICIO_NARR + g["palavras"][j + 1]["ini"] if j + 1 < len(g["palavras"]) else b
            if fim_w < b:
                js.append(f'tl.set("#l{i}w{j}", {{ color: "#ffffff" }}, {max(fim_w, t0 + 0.02):.3f});')
        js.append(f'tl.set("#l{i}", {{ visibility: "hidden" }}, {b:.3f});')
    corpo = "\n    ".join(blocos)
    codigo = "\n    ".join(js)
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    .lg {{ position: absolute; left: {(W - 1560) // 2}px; width: 1560px; bottom: 124px; text-align: center;
      font-weight: 700; font-size: 46px; line-height: 1.25; color: #fff; visibility: hidden;
      text-shadow: 0 3px 0 rgba(0,0,0,.7), 0 0 16px rgba(0,0,0,.6); }}
    .lg .w {{ display: inline-block; }}
  </style>
  <div id="root" data-composition-id="legendas" data-width="{W}" data-height="{H}">
    {corpo}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    {codigo}
    window.__timelines["legendas"] = tl;
  </script>
</template>
"""


def _encerramento(cfg):
    marca = _e(cfg["canal"]["nome"].upper())
    handle = _e(cfg["canal"]["handle"])
    return f"""<template>
  {{GSAP}}
  <style>
    #root {{ position: absolute; inset: 0; font-family: "Inter", sans-serif; }}
    #en-marca {{ position: absolute; left: 0; width: {W}px; top: 150px; text-align: center; font-weight: 900;
      font-size: 40px; letter-spacing: 12px; color: {OURO}; }}
    #en-texto {{ position: absolute; left: 260px; width: {W - 520}px; top: 230px; text-align: center; font-weight: 800;
      font-size: 54px; line-height: 1.2; color: #fff; }}
    #en-botao {{ position: absolute; left: {W // 2 - 230}px; width: 460px; top: 400px; padding: 22px 0; text-align: center;
      border-radius: 999px; background: {OURO}; color: #111; font-weight: 900; font-size: 40px; letter-spacing: 2px; }}
    #en-handle {{ position: absolute; left: 0; width: {W}px; top: 520px; text-align: center; font-weight: 500;
      font-size: 34px; color: rgba(255,255,255,.8); }}
  </style>
  <div id="root" data-composition-id="encerramento" data-width="{W}" data-height="{H}">
    <div id="en-marca">{marca}</div>
    <div id="en-texto">Se essa mensagem fez sentido, fique por perto.</div>
    <div id="en-botao">INSCREVA-SE</div>
    <div id="en-handle">{handle}</div>
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    tl.fromTo("#en-marca", {{ opacity: 0, y: -16 }}, {{ opacity: 1, y: 0, duration: 0.5, ease: "power2.out" }}, 0.1);
    tl.fromTo("#en-texto", {{ opacity: 0, y: 24 }}, {{ opacity: 1, y: 0, duration: 0.6, ease: "power3.out" }}, 0.3);
    tl.fromTo("#en-botao", {{ opacity: 0, scale: 0.85 }}, {{ opacity: 1, scale: 1, duration: 0.5, ease: "back.out(2)" }}, 0.8);
    tl.fromTo("#en-handle", {{ opacity: 0 }}, {{ opacity: 1, duration: 0.5 }}, 1.1);
    tl.to("#en-botao", {{ scale: 1.05, duration: 0.6, ease: "sine.inOut", yoyo: true, repeat: 5 }}, 2.0);
    window.__timelines["encerramento"] = tl;
  </script>
</template>
"""


def montar_projeto(pasta, rot, cfg, narracao, dur_narr, palavras, blocos, fps):
    """Escreve o projeto HyperFrames do vídeo longo em `pasta` e devolve (duração total, grupos de legenda)."""
    if pasta.exists():
        shutil.rmtree(pasta)
    (pasta / "assets").mkdir(parents=True)
    (pasta / "compositions").mkdir()
    shutil.copy(narracao, pasta / "assets" / "narracao.wav")
    gsap = os.environ.get("GSAP_JS", "")
    if gsap and Path(gsap).is_file():
        shutil.copy(gsap, pasta / "assets" / "gsap.min.js")
        tag = editor_hf.GSAP_TAG
    else:
        tag = f'<script src="{editor_hf.GSAP_CDN}"></script>'
    total = total_video(dur_narr)
    fim_narr = round(INICIO_NARR + dur_narr + 1.0, 3)
    tempos = tempos_blocos(blocos, dur_narr)
    grupos = grupos_legenda(palavras, dur_narr)
    comps = {"fundo": _fundo(total, dur_narr, cfg), "abertura": _abertura(rot, cfg), "frases": _frases(tempos),
             "legendas": _legendas(grupos), "encerramento": _encerramento(cfg)}
    for nome, html_ in comps.items():
        (pasta / "compositions" / f"{nome}.html").write_text(html_.replace("{GSAP}", tag), encoding="utf-8")
    host = f'data-width="{W}" data-height="{H}"'

    def faixa(nome, ini, dur, trilha, z, tipo="graphics"):
        return (f'<div id="{nome}" data-composition-id="{nome}" data-composition-src="compositions/{nome}.html" '
                f'data-start="{ini}" data-duration="{round(dur, 3)}" data-track-index="{trilha}" '
                f'data-track-kind="{tipo}" {host} style="z-index:{z}"></div>')

    partes = [faixa("fundo", 0, total, 0, 1),
              faixa("abertura", 0, ABERTURA, 1, 2),
              faixa("frases", 0, fim_narr, 2, 3),
              faixa("legendas", 0, fim_narr, 3, 4, "captions"),
              faixa("encerramento", fim_narr, ENCERRAMENTO, 4, 5),
              f'<audio id="narracao" class="clip" data-start="{INICIO_NARR}" data-duration="{round(dur_narr, 3)}" '
              f'data-track-index="5" src="assets/narracao.wav" data-volume="1"></audio>']
    corpo = "\n      ".join(partes)
    (pasta / "index.html").write_text(f"""<!doctype html>
<html lang="pt-BR">
  <head><meta charset="utf-8"><title>{_e(rot['titulo'])}</title>
    {tag}</head>
  <body style="margin:0;background:#000">
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" data-fps="{fps}" {host}>
      {corpo}
    </div>
    <script>
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
  </body>
</html>
""", encoding="utf-8")
    (pasta / "grupos.json").write_text(json.dumps(grupos, ensure_ascii=False), encoding="utf-8")
    return total, grupos


def checar(pasta, log):
    """`hyperframes check` sem a área do Shorts (vídeo 16:9); só erros reprovam."""
    p = subprocess.run([editor_hf.cli(), "check", "--json", "--safe-zone", "standard", "--no-craft", "--no-contrast",
                        "--samples", "12", "--budget", "8m"], cwd=pasta, env=editor_hf._env(),
                       capture_output=True, text=True, timeout=900)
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


def renderizar(pasta, destino, qualidade, fps):
    tmp = destino.with_name(destino.stem + ".parcial.mp4")
    tmp.unlink(missing_ok=True)
    p = subprocess.run([editor_hf.cli(), "render", "--quality", qualidade, "--fps", str(fps), "-o", str(tmp.resolve())],
                       cwd=pasta, env=editor_hf._env(), capture_output=True, text=True, timeout=4 * 3600)
    if p.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 100_000:
        raise RuntimeError(f"render do HyperFrames falhou: {(p.stderr or p.stdout)[-600:]}")
    tmp.replace(destino)
    return destino


def capa(rot, cfg, destino, base):
    """Miniatura 1280×720: projeto à parte com o fundo e a abertura sem título, capa em letras maiores."""
    pasta = Path(base) / "_capa"
    shutil.rmtree(pasta, ignore_errors=True)
    (pasta / "assets").mkdir(parents=True)
    (pasta / "compositions").mkdir()
    gsap = os.environ.get("GSAP_JS", "")
    if gsap and Path(gsap).is_file():
        shutil.copy(gsap, pasta / "assets" / "gsap.min.js")
        tag = editor_hf.GSAP_TAG
    else:
        tag = f'<script src="{editor_hf.GSAP_CDN}"></script>'
    fundo = _fundo(5, 0, cfg, miniatura=True).replace('<div id="fd-trilho" data-layout-ignore></div>', '')
    for nome, html_ in (("fundo", fundo), ("abertura", _abertura(rot, cfg, miniatura=True))):
        (pasta / "compositions" / f"{nome}.html").write_text(html_.replace("{GSAP}", tag), encoding="utf-8")
    host = f'data-width="{W}" data-height="{H}"'
    (pasta / "index.html").write_text(f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>capa</title>{tag}</head>
  <body style="margin:0;background:#000">
    <div id="root" data-composition-id="main" data-start="0" data-duration="5" {host}>
      <div id="fundo" data-composition-id="fundo" data-composition-src="compositions/fundo.html" data-start="0"
        data-duration="5" data-track-index="0" data-track-kind="graphics" {host} style="z-index:1"></div>
      <div id="abertura" data-composition-id="abertura" data-composition-src="compositions/abertura.html"
        data-start="0" data-duration="5" data-track-index="1" data-track-kind="graphics" {host} style="z-index:2"></div>
    </div>
    <script>window.__timelines["main"] = gsap.timeline({{ paused: true }});</script>
  </body>
</html>
""", encoding="utf-8")
    snap = pasta / "_snap"
    subprocess.run([editor_hf.cli(), "snapshot", "--at", "3", "--no-end", "-o", str(snap.resolve())],
                   cwd=pasta, env=editor_hf._env(), capture_output=True, text=True, timeout=600)
    pngs = sorted(snap.glob("*.png"))
    if pngs:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(pngs[0]), "-vf", "scale=1280:720", "-q:v", "2",
                        str(destino)], check=True)
    shutil.rmtree(pasta, ignore_errors=True)
    return destino if Path(destino).exists() else None


# ───────────────────────────── plano B: ffmpeg + ASS ─────────────────────────────

def _ass_txt(s):
    return str(s).replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _ts(s):
    s = max(0.0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def render_ffmpeg(rot, cfg, narracao, dur_narr, palavras, blocos, destino, fps):
    """Mesmo conteúdo sem HyperFrames: fundo escuro fixo, abertura, capítulos, frase e legenda em ASS."""
    total = total_video(dur_narr)
    pasta = Path(destino).parent
    ass = pasta / "longo.ass"
    cab = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Marca,Inter,30,&H0000D7FF,&H0000D7FF,&H00000000,&H00000000,1,0,0,0,100,100,6,0,1,0,0,7,72,72,52,1
Style: Capa,Inter,120,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,4,0,5,140,140,0,1
Style: Titulo,Inter,40,&H00DDDDDD,&H00DDDDDD,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,5,260,260,0,1
Style: CapN,Inter,30,&H0000D7FF,&H0000D7FF,&H00000000,&H00000000,1,0,0,0,100,100,10,0,1,0,0,5,200,200,0,1
Style: CapT,Inter,76,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,3,0,5,200,200,0,1
Style: Frase,Inter,84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,4,0,5,210,210,0,1
Style: Legenda,Inter,46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,180,180,96,1
Style: Fim,Inter,54,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,3,0,5,260,260,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = [f"Dialogue: 1,0:00:00.00,{_ts(total)},Marca,,0,0,0,,{_ass_txt(cfg['canal']['nome']).upper()}"]
    capa_txt = "\\N".join(linhas_equilibradas(_ass_txt(rot["capa"]).upper(), 2, 18))
    ev.append(f"Dialogue: 2,0:00:00.20,{_ts(ABERTURA)},Capa,,0,0,0,,{{\\fad(400,500)\\pos({W // 2},460)}}{capa_txt}")
    ev.append(f"Dialogue: 2,0:00:00.90,{_ts(ABERTURA)},Titulo,,0,0,0,,{{\\fad(400,500)\\pos({W // 2},700)}}"
              f"{_ass_txt(rot['titulo'])}")
    for t in tempos_blocos(blocos, dur_narr):
        if t["cap"]:
            c = t["cap"]
            ev.append(f"Dialogue: 2,{_ts(c['ini'])},{_ts(c['fim'])},CapN,,0,0,0,,{{\\fad(300,300)\\pos({W // 2},400)}}"
                      f"CAPÍTULO {c['n']}")
            ev.append(f"Dialogue: 2,{_ts(c['ini'] + 0.15)},{_ts(c['fim'])},CapT,,0,0,0,,{{\\fad(300,300)\\pos({W // 2},490)}}"
                      f"{_ass_txt(c['titulo'])}")
        fr = "\\N".join(linhas_equilibradas(_ass_txt(t["frase"]), 3, 30))
        ev.append(f"Dialogue: 2,{_ts(t['ini'])},{_ts(t['fim'])},Frase,,0,0,0,,{{\\fad(450,350)\\pos({W // 2},470)}}{fr}")
    for g in grupos_legenda(palavras, dur_narr):
        ps = g["palavras"]
        for j, p in enumerate(ps):
            a = INICIO_NARR + p["ini"]
            b = INICIO_NARR + (ps[j + 1]["ini"] if j + 1 < len(ps) else g["fim"])
            if b <= a:
                continue
            txt = " ".join((f"{{\\c&H0000D7FF&}}{_ass_txt(q['texto'])}{{\\c&H00FFFFFF&}}" if k == j
                            else _ass_txt(q["texto"])) for k, q in enumerate(ps))
            ev.append(f"Dialogue: 3,{_ts(a)},{_ts(b)},Legenda,,0,0,0,,{txt}")
    fim_narr = INICIO_NARR + dur_narr + 1.0
    ev.append(f"Dialogue: 2,{_ts(fim_narr)},{_ts(total)},Fim,,0,0,0,,{{\\fad(400,0)\\pos({W // 2},300)}}"
              f"Se essa mensagem fez sentido, fique por perto.\\N{{\\c&H0000D7FF&}}INSCREVA-SE · "
              f"{_ass_txt(cfg['canal']['handle'])}")
    ass.write_text(cab + "\n".join(ev) + "\n", encoding="utf-8")
    esc = str(ass).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    atraso = int(INICIO_NARR * 1000)
    tmp = Path(destino).with_name(Path(destino).stem + ".parcial.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x101016:s={W}x{H}:r={fps}:d={total:.2f}",
                    "-i", str(narracao), "-filter_complex",
                    f"[0:v]vignette=PI/4,ass='{esc}':fontsdir='/usr/share/fonts',format=yuv420p[v];"
                    f"[1:a]adelay={atraso},apad,atrim=0:{total:.2f},aresample=48000[a]",
                    "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-movflags", "+faststart", "-t", f"{total:.2f}", str(tmp)],
                   check=True, capture_output=True, text=True)
    tmp.replace(destino)
    ass.unlink(missing_ok=True)
    return destino
