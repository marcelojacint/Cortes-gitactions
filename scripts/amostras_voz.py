"""Amostras de voz para os vídeos longos de autoajuda do Corte de Mestre.

Gera o mesmo texto em várias vozes sintéticas, com o mesmo tratamento de áudio (corte de grave, compressão leve
e volume padrão de YouTube), e monta uma página para ouvir e comparar. Roda no PC do Marcelo pelo workflow
"Vozes — amostras"; os arquivos ficam em ~/Música/vozes-corte-de-mestre (ou ~/vozes-corte-de-mestre).

Nenhuma amostra imita uma pessoa real: o "estilo locutor" é só voz grave, pausada e acolhedora.
"""
import asyncio
import base64
import html
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import wave
from pathlib import Path

TEXTO = ("Existe um momento na vida em que você percebe que esperar não é mais uma opção. "
         "Não é sobre ter mais tempo. É sobre decidir o que realmente importa. "
         "Respire fundo. Escolha uma coisa, só uma, e comece hoje. "
         "Daqui a um ano, você vai agradecer por ter começado agora.")

ESTILO = ("Leia como um locutor clássico brasileiro: voz grave, pausada e calorosa, tom solene e acolhedor, "
          "com pausas naturais entre as frases, sem pressa. Não imite nenhuma pessoa real.")
try:  # o mesmo estilo dos vídeos longos (config-cortes.yml → longos.voz.estilo), para ouvir o que vai ao ar
    import yaml
    ESTILO = yaml.safe_load((Path(__file__).resolve().parent.parent / "config-cortes.yml").read_text(
        encoding="utf-8"))["longos"]["voz"]["estilo"].strip() or ESTILO
except Exception:  # noqa: BLE001
    pass

# (arquivo, rótulo, voz do edge-tts, velocidade, tom)
EDGE = [
    ("01-antonio", "Antonio (Microsoft, a voz dos cortes hoje)", "pt-BR-AntonioNeural", "+0%", "+0Hz"),
    ("02-antonio-locutor", "Antonio mais grave e pausado (estilo locutor)", "pt-BR-AntonioNeural", "-12%", "-10Hz"),
    ("03-francisca", "Francisca (Microsoft)", "pt-BR-FranciscaNeural", "-5%", "+0Hz"),
    ("04-thalita", "Thalita multilíngue (Microsoft)", "pt-BR-ThalitaMultilingualNeural", "-5%", "+0Hz"),
    ("05-andrew", "Andrew multilíngue falando português (Microsoft)", "en-US-AndrewMultilingualNeural", "-8%", "-4Hz"),
    ("06-brian", "Brian multilíngue falando português (Microsoft)", "en-US-BrianMultilingualNeural", "-8%", "-4Hz"),
    ("07-remy", "Rémy multilíngue falando português (Microsoft)", "fr-FR-RemyMultilingualNeural", "-8%", "-4Hz"),
]
KOKORO = [
    ("08-kokoro-alex", "Kokoro Alex (grátis, roda no PC)", "pm_alex"),
    ("09-kokoro-santa", "Kokoro Santa (grátis, roda no PC)", "pm_santa"),
]
GEMINI = [  # vozes masculinas graves do Gemini TTS, com o estilo pedido por texto
    ("10-gemini-charon", "Gemini TTS Charon, estilo locutor (Google)", "Charon"),
    ("11-gemini-orus", "Gemini TTS Orus, firme e imponente (Google) — a escolhida para os vídeos longos", "Orus"),
    ("14-gemini-alnilam", "Gemini TTS Alnilam, firme (Google)", "Alnilam"),
    ("12-gemini-algenib", "Gemini TTS Algenib, estilo locutor (Google)", "Algenib"),
    ("13-gemini-iapetus", "Gemini TTS Iapetus, estilo locutor (Google)", "Iapetus"),
]
GEMINI_MODELOS = ["gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"]

TRATAMENTO = ("highpass=f=70,acompressor=threshold=-20dB:ratio=2:attack=20:release=250,"
              "loudnorm=I=-16:TP=-1.5:LRA=7")


def log(msg):
    print(msg, flush=True)


def tratar(origem, destino):
    """Mesmo tratamento em todas: compara a voz, não o volume."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(origem), "-af", TRATAMENTO, "-ar", "48000",
                    "-ac", "1", "-c:a", "libmp3lame", "-b:a", "160k", str(destino)], check=True)


async def _edge(voz, vel, tom, arq):
    import edge_tts
    await edge_tts.Communicate(TEXTO, voz, rate=vel, pitch=tom).save(str(arq))


def gemini(voz, arq_wav):
    chave = os.environ.get("GEMINI_API_KEY", "").strip()
    if not chave:
        return "sem a chave GEMINI_API_KEY"
    corpo = {"contents": [{"parts": [{"text": f"{ESTILO}\n\n{TEXTO}"}]}],
             "generationConfig": {"responseModalities": ["AUDIO"],
                                  "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voz}}}}}
    ultimo = ""
    for modelo in GEMINI_MODELOS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
        req = urllib.request.Request(url, data=json.dumps(corpo).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "x-goog-api-key": chave})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                dados = json.loads(r.read())
            parte = dados["candidates"][0]["content"]["parts"][0]["inlineData"]
            pcm = base64.b64decode(parte["data"])
            taxa = 24000
            for pedaco in str(parte.get("mimeType", "")).split(";"):
                if pedaco.strip().startswith("rate="):
                    taxa = int(pedaco.split("=")[1])
            with wave.open(str(arq_wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(taxa)
                w.writeframes(pcm)
            return f"ok ({modelo})"
        except (urllib.error.HTTPError, urllib.error.URLError, KeyError, IndexError) as e:
            det = e.read()[:200].decode(errors="ignore") if isinstance(e, urllib.error.HTTPError) else str(e)
            ultimo = f"{modelo}: {det}"
    return f"falhou ({ultimo})"


def escrever_pagina(pasta, feitas):
    linhas = "\n".join(
        f'<div class="v"><div class="n">{html.escape(n.split("-")[0])}</div><div class="t">{html.escape(r)}</div>'
        f'<audio controls preload="none" src="{html.escape(n)}.mp3"></audio></div>' for n, r in feitas)
    (pasta / "ouvir.html").write_text(f"""<!doctype html><html lang="pt-BR"><meta charset="utf-8">
<title>Vozes — Corte de Mestre</title>
<style>body{{font-family:system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 16px;background:#111;color:#eee}}
h1{{font-size:22px}}p{{color:#bbb;line-height:1.5}}.v{{display:grid;grid-template-columns:40px 1fr;gap:4px 12px;
padding:14px 0;border-bottom:1px solid #333}}.n{{grid-row:span 2;font-size:22px;font-weight:800;color:#FFD700}}
audio{{width:100%}}</style>
<h1>Vozes para os vídeos longos — Corte de Mestre</h1>
<p>Mesmo texto e mesmo tratamento de áudio em todas. Ouça com fone e anote os números das que
soarem mais naturais e confortáveis.</p>
<p><em>“{html.escape(TEXTO)}”</em></p>
{linhas}
</html>""", encoding="utf-8")


def main():
    base = Path.home() / "Música"
    if not base.is_dir():
        base = Path.home() / "Music" if (Path.home() / "Music").is_dir() else Path.home()
    pasta = base / "vozes-corte-de-mestre"
    if pasta.exists():
        shutil.rmtree(pasta)
    pasta.mkdir(parents=True)
    tmp = pasta / ".bruto"
    tmp.mkdir()
    feitas = []

    for nome, rotulo, voz, vel, tom in EDGE:
        bruto = tmp / f"{nome}.mp3"
        try:
            asyncio.run(_edge(voz, vel, tom, bruto))
            tratar(bruto, pasta / f"{nome}.mp3")
            feitas.append((nome, rotulo))
            escrever_pagina(pasta, feitas)
            log(f"ok   {nome}: {rotulo}")
        except Exception as e:  # noqa: BLE001
            log(f"pulei {nome} ({str(e)[-160:]})")

    for nome, rotulo, voz in GEMINI:
        bruto = tmp / f"{nome}.wav"
        r = gemini(voz, bruto)
        if r.startswith("ok"):
            tratar(bruto, pasta / f"{nome}.mp3")
            feitas.append((nome, rotulo))
            escrever_pagina(pasta, feitas)
            log(f"ok   {nome}: {rotulo} {r}")
        else:
            log(f"pulei {nome} ({r})")

    hf = os.environ.get("HYPERFRAMES_BIN") or shutil.which("hyperframes")
    for nome, rotulo, voz in KOKORO:
        if not hf:
            log(f"pulei {nome} (sem o HyperFrames)")
            continue
        bruto = tmp / f"{nome}.wav"
        p = subprocess.run([hf, "tts", TEXTO, "--voice", voz, "--lang", "pt-br", "--speed", "0.92",
                            "--output", str(bruto)], capture_output=True, text=True, timeout=900)
        if p.returncode == 0 and bruto.exists():
            tratar(bruto, pasta / f"{nome}.mp3")
            feitas.append((nome, rotulo))
            escrever_pagina(pasta, feitas)
            log(f"ok   {nome}: {rotulo}")
        else:
            log(f"pulei {nome} ({(p.stderr or p.stdout)[-200:]})")

    shutil.rmtree(tmp, ignore_errors=True)
    escrever_pagina(pasta, feitas)
    log(f"\n{len(feitas)} amostra(s) em {pasta}")
    log(f"Abra {pasta / 'ouvir.html'} no navegador para ouvir.")
    if not feitas:
        sys.exit(1)


if __name__ == "__main__":
    main()
