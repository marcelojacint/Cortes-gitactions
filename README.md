# Cortes-gitactions — canal Corte de Mestre

Cortes verticais (Shorts) diários de empresários e comunicadores, para o canal
[Corte de Mestre](https://www.youtube.com/@cortesdemestre). Tudo grátis: GitHub Actions, yt-dlp, ffmpeg,
faster-whisper, edge-tts e a API oficial do YouTube.

## Como roda todo dia

| Horário (Brasília) | Quem | O quê |
| --- | --- | --- |
| 13:30 | GitHub Actions — `Cortes — coleta diária` | Lê o feed das fontes liberadas e guarda a legenda dos vídeos novos em `data/transcricoes/` (não baixa vídeo) |
| 14:47 | Tarefa agendada do Claude | `cortes.py exportar`, escolhe 3 trechos de 20 a 58 s, escreve título, gancho, contexto e comentário, `cortes.py salvar` e envia `cortes/roteiros/AAAA-MM-DD.json` |
| logo depois | GitHub Actions — `Cortes — cortar, legendar e postar` | Baixa só os trechos, reenquadra em 1080×1920, legenda palavra a palavra, narra o comentário final, envia ao YouTube e abre a issue "✂️ Cortes de AAAA-MM-DD" |
| 17:00 · 19:00 · 21:00 | YouTube | Os 3 Shorts ficam públicos (fora do modo teste) |

Os vídeos também ficam como artefato da execução por 7 dias (aba *Actions*).

## Configuração única

1. **Permissão do Claude no GitHub:** inclua este repositório no app do Claude em
   <https://github.com/apps/claude/installations/select_target> (*Repository access*).
2. **Secrets** (*Settings → Secrets and variables → Actions*):
   - `YT_CLIENT_ID` e `YT_CLIENT_SECRET`: os mesmos do `radar-github-50k`.
   - `YT_REFRESH_TOKEN`: **um token novo, do canal Corte de Mestre**. Em
     <https://developers.google.com/oauthplayground>, na engrenagem marque *Use your own OAuth credentials* e cole
     o ID e a chave. Autorize o escopo `https://www.googleapis.com/auth/youtube` e, quando o Google perguntar qual
     conta ou canal usar, escolha **Corte de Mestre**. Clique em *Exchange authorization code for tokens* e copie o
     *Refresh token*. A postagem confere o canal do token e recusa qualquer outro (nunca posta no IA para Pessoas).
   - `YT_COOKIES` (opcional): só se a coleta ou o download falharem com *"Sign in to confirm you're not a bot"*.
     Exporte os cookies do youtube.com de uma conta Google secundária no formato `cookies.txt` (Netscape) e cole o
     conteúdo. A conta usada pode ser bloqueada pelo YouTube; não use a sua conta principal.
3. Rode **Cortes — coleta diária** em *Actions* para a primeira coleta.

## Rodar no seu PC (obrigatório para baixar do YouTube)

O YouTube bloqueia o download nos servidores do GitHub, mesmo com cookies. Por isso a coleta e a edição rodam
num runner do GitHub instalado no seu PC (Fedora ou Ubuntu/Debian), que usa a sua internet:

1. Em **Settings → Actions → Runners → New self-hosted runner**, copie o token da linha `./config.sh ... --token`.
2. No terminal do PC: `curl -fsSL https://raw.githubusercontent.com/marcelojacint/Cortes-gitactions/main/scripts/preparar-pc.sh -o preparar-pc.sh && bash preparar-pc.sh SEU_TOKEN`
3. Crie a variável de repositório `CORTES_RUNNER` = `self-hosted` (**Settings → Secrets and variables → Actions → Variables**).
   Sem ela, tudo volta a rodar nos servidores do GitHub.

Jobs que chegam com o PC desligado ficam na fila e rodam quando ele ligar.

## Edição com HyperFrames

Cada corte é editado com o [HyperFrames](https://github.com/heygen-com/hyperframes) (HTML + GSAP renderizado em
vídeo, versão fixada no workflow): gancho no topo, contexto no canto do vídeo, crédito, legenda palavra a palavra
com a palavra falada em dourado e o cartão final com o comentário narrado. Tudo fica dentro da área que a interface
do Shorts deixa livre, conferido por `hyperframes check --safe-zone shorts` antes do render. Se o HyperFrames falhar,
o corte sai pelo editor antigo (ffmpeg + legenda ASS). O artefato de cada execução traz o vídeo e três quadros
(`quadros/1-gancho.jpg`, `2-meio.jpg`, `3-fim.jpg`) para conferir sem assistir. Para voltar ao editor antigo:
um bloco `edicao:` com `editor: ffmpeg` no `config-cortes.yml`.

## Visibilidade dos cortes (`postagem.visibilidade` no `config-cortes.yml`)

- `privado` (atual): o corte sobe **privado**; você confere no YouTube Studio e muda para público os que aprovar.
  A issue de cada dia traz os links e o atalho para o Studio.
- `nao_listado`: sobe não listado, para assistir pelo link antes de publicar.
- `agendado`: sobe agendado e vira público sozinho nos `horarios` (17:00, 19:00, 21:00).
- `publico`: já sobe público.

Para tornar públicos cortes que já subiram: rode o workflow **Cortes — cortar, legendar e postar** em *Actions* com
`publicar_ids` = IDs do YouTube separados por vírgula (ou `todos`).

## Quem pode ser cortado (`fontes` no `config-cortes.yml`)

A coleta só usa fontes com `autorizacao: confirmada` (OK por escrito; guarde o print) ou `publica` (o dono incentiva
cortes em público). Para ligar uma fonte nova, preencha `canal_id` (o `UC...` do canal) e mude a autorização.
`zoom` aproxima o centro da imagem (1.0 = vídeo inteiro).

Regras que a tarefa do Claude segue ao escolher: nada de campanha eleitoral ou pedido de voto, nada de trecho que
a Justiça mandou tirar do ar, nada de ataque pessoal, acusação ou vida privada de terceiros, e cada corte precisa
se sustentar sozinho.

## Vídeos longos de autoajuda (3 por semana)

| Quando | Quem | O quê |
| --- | --- | --- |
| segunda, quarta e sexta | Tarefa agendada do Claude | `longos.py pauta`, escreve um roteiro original de 8 a 13 min (blocos com frase-chave e narração, capítulos), `longos.py salvar` e envia `longos/roteiros/AAAA-MM-DD.json` |
| logo depois | GitHub Actions — `Longos — narrar, montar e postar` | Narra com a voz do Gemini, sincroniza a legenda (faster-whisper), monta as frases animadas no HyperFrames (1920×1080, 25 fps), gera a miniatura e envia ao YouTube com a mesma `postagem.visibilidade` dos cortes |

- **Voz:** Gemini TTS, voz `Orus` (firme, imponente) com o estilo de locutor descrito em `longos.voz.estilo`.
  Precisa do secret **`GEMINI_API_KEY`** (chave grátis em <https://aistudio.google.com/apikey>). Sem a chave o
  vídeo **espera** por ela (o workflow tenta de novo todo dia às 19:40). Se o Gemini falhar 3 vezes (cota do dia,
  por exemplo), o vídeo sai com a voz reserva (Antonio, Microsoft, mais grave e pausado).
- **Trocar a voz:** rode **Vozes — amostras** em *Actions* (com a chave, entram Orus, Charon, Alnilam, Algenib e
  Iapetus lendo com o mesmo estilo dos vídeos) e mude `longos.voz.gemini_voz`.
- **Música de fundo (opcional):** ponha uma trilha livre de direitos no repositório e o caminho em `longos.musica`.
- O render de um vídeo de 10 min leva de 20 a 40 min no PC. O artefato da execução guarda o vídeo, a
  `capa.jpg` (miniatura) e três quadros por 7 dias. A miniatura só sobe pela API se o canal for verificado por telefone.

## Comandos

```bash
python3 scripts/cortes.py coletar        # Actions
python3 scripts/cortes.py exportar       # tarefa do Claude → .cortes/pendentes.json e .cortes/video_<id>.txt
python3 scripts/cortes.py salvar .cortes/escolha.json
python3 scripts/cortes.py renderizar     # Actions
python3 scripts/cortes.py postar         # Actions
python3 scripts/cortes.py canal          # Actions, manual: descrição do canal + vídeos antigos privados
python3 scripts/longos.py pauta         # tarefa do Claude → .longos/pauta.json (regras, últimos longos, temas dos cortes)
python3 scripts/longos.py salvar .longos/roteiro.json
python3 scripts/longos.py renderizar    # Actions (GEMINI_API_KEY)
python3 scripts/longos.py postar        # Actions
```

Teste local da renderização com um arquivo qualquer: `CORTES_FONTE_LOCAL=/caminho/video.mp4 python3 scripts/cortes.py renderizar`.
