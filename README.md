# Gravador de VODs

Programa em Python para Windows que monitora canais do YouTube, da Twitch e da Kick em segundo plano e grava as lives automaticamente, com um painel web local para acompanhar tudo.

Projeto pessoal, feito para estudo.

## O que ele faz

- Verifica os canais em segundo plano e começa a gravar sozinho quando a live entra no ar
- Grava até 4 lives ao mesmo tempo, sem duplicar o mesmo canal
- Tenta reconectar se a conexão cair e junta as partes no final
- Converte para MP4 sem recodificar
- Limita o espaço usado em disco (20 GB por padrão)
- Recupera gravações interrompidas por queda de energia ou fechamento do programa
- Mostra canais, histórico, miniaturas e espaço usado em um painel no navegador, também acessível pelo celular na mesma rede

## Como usar

Dê dois cliques em `instalar.bat`. Ele instala o Python e o FFmpeg, se faltarem, e abre o painel. Nas próximas vezes, use `iniciar.bat`.

Pela linha de comando, com o ambiente virtual ativo:

```
python main.py add youtube @canal
python main.py add twitch canal
python main.py add kick canal
python main.py run
python main.py list
python main.py history
```

As configurações ficam em `config.json`, criado no primeiro uso.

## Como funciona

1. O `watcher` consulta cada canal a cada 60 segundos, com variação aleatória e espera crescente em caso de erro.
2. Quando o canal está ao vivo, o `recorder` abre uma sessão de gravação em uma thread própria.
3. O FFmpeg (YouTube e Kick) ou o Streamlink (Twitch) grava em `.ts`, formato que resiste a quedas.
4. No fim, as partes são unidas e convertidas para `.mp4` com `-c copy`.
5. Canais, estados e histórico ficam em um banco SQLite local.

## Estrutura

| Arquivo | Função |
|---|---|
| `main.py` | Entrada do programa, linha de comando e logs |
| `watcher.py` | Agendamento das verificações |
| `recorder.py` | Gravação, reconexão, conversão e recuperação |
| `quota.py` | Limite de espaço em disco |
| `storage.py` | Banco de dados SQLite |
| `painel.py`, `painel.html` | Servidor e interface do painel |
| `acesso.py` | Senha e sessões do painel |
| `media.py` | Miniaturas e fotos dos canais |
| `search.py` | Busca de canais |
| `extractors/` | Um módulo por plataforma |

## Tecnologias

Python, SQLite, FFmpeg, yt-dlp, Streamlink, HTML, CSS e JavaScript.

## Uso responsável

Grave apenas lives que você tem autorização para gravar e respeite os termos de cada plataforma. O programa não contorna DRM, conteúdo pago nem lives privadas.

## Acesso pelo celular

No PC, o painel abre direto. Os outros aparelhos da rede só entram com senha, e ficam bloqueados até você criar uma em **Senha do celular**, no painel do PC. O programa guarda apenas o hash da senha, em `data/`, e bloqueia o aparelho por 5 minutos depois de 5 erros.

A conexão usa HTTP, sem criptografia. Use somente em uma rede de confiança.
