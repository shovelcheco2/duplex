# Duplex

[![Versão](https://img.shields.io/github/v/release/shovelcheco2/duplex?label=vers%C3%A3o)](https://github.com/shovelcheco2/duplex/releases/latest)
[![Plataforma](https://img.shields.io/badge/plataforma-GNOME%20%2B%20Android%2014%2B-informational)](#requisitos)
[![Licença](https://img.shields.io/badge/licen%C3%A7a-MIT-green)](LICENSE)

Duplex conecta um celular Android a um computador Linux com GNOME pela rede local. Ele envia arquivos, textos e links nos dois sentidos e mostra a bateria do celular, sem conta, servidor externo ou telemetria.

O computador roda um serviço pequeno e um app GTK 4 com libadwaita. O celular roda um app próprio em Material 3. A conexão é cifrada, e o pareamento por QR fixa o certificado do computador.

![Janela do Duplex com o celular conectado, botões de envio, uma transferência concluída e a lista de textos e links recebidos](docs/janela.png)

- Parear por QR code, sem criar conta, com aceite no computador
- Enviar arquivos, textos e links do celular para o computador, inclusive pelo menu Compartilhar do Android
- Enviar arquivos, textos e links do computador para o celular
- Aceitar ou recusar cada arquivo antes de ele ser gravado
- Ver progresso, cancelar e saber se a transferência terminou ou falhou
- Ver a bateria do celular e se ele está conectado
- Copiar um texto recebido ou abrir um link só quando quiser
- Pausar o serviço e desparear por qualquer um dos lados

## Instalação

```sh
curl -fsSL https://raw.githubusercontent.com/shovelcheco2/duplex/main/instalar.sh | bash
```

Instala em `~/.local`, sem `sudo`: o app no menu, o serviço de usuário do systemd (inicia com a sessão) e um ambiente Python próprio com as dependências. Do repositório clonado, o mesmo vale com `./instalar.sh`.

No celular, baixe o `duplex-X.Y.Z.apk` da [última release](https://github.com/shovelcheco2/duplex/releases/latest) e instale (o Android pede para permitir apps de fora da Play Store).

Para rodar sem instalar, a partir do repositório:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install aiohttp qrcode
PYTHONPATH=desktop .venv/bin/python -m duplex_service serve &
PYTHONPATH=desktop .venv/bin/python -m duplex_ui
```

Desinstalar: `./instalar.sh --remover`.

### Requisitos

- Desktop: Python 3.12 ou mais novo, PyGObject com GTK 4 e libadwaita 1.5 ou mais novo, `python3-cryptography` e `python3-venv`. Testado no Ubuntu 26.04.1 com GNOME 50.1 em Wayland.
- Android 14 ou mais novo. O leitor de QR usa o Google Play Services; sem ele, dá para colar o código.
- Os dois na mesma rede local, sem isolamento de clientes no roteador.

Detalhes em [docs/compatibility.md](docs/compatibility.md).

### Limitações

- O celular só fica conectado com o app aberto. Fechou o app, a sessão cai e volta quando ele abrir de novo.
- Só a rede local. Conexão de qualquer lugar está no planejamento futuro.
- Se houver firewall no computador, libere a porta 41730 para a sua rede, por exemplo: `sudo ufw allow from 192.168.0.0/16 to any port 41730 proto tcp`.

## Uso

### Parear

No computador, abra o Duplex e clique em **Parear celular**. No celular, abra o Duplex, toque em **Escanear código** e confira o nome do computador. O computador pergunta se o aparelho é o seu: aceite só se for.

### Enviar e receber

No computador, use **Enviar arquivo**, **Enviar texto** ou **Enviar link**. Ao chegar, o celular pede para aceitar o arquivo, que vai para a pasta Downloads.

No celular, use os botões da tela ou o menu **Compartilhar** de outro app e escolha **Enviar ao computador**. Arquivos que chegam no computador esperam o aceite na lista de transferências e vão para a pasta configurada nas Preferências (Downloads por padrão). Um arquivo nunca substitui outro com o mesmo nome: o Duplex acrescenta um número.

Textos e links recebidos ficam em **Atividade**, com botões para copiar e abrir.

### Atalhos

| Atalho | Ação |
|---|---|
| Ctrl+O | Enviar arquivo |
| Ctrl+T | Enviar texto |
| Ctrl+L | Enviar link |
| Ctrl+, | Preferências |
| Ctrl+W | Fechar a janela |
| Ctrl+Q | Sair |

### Linha de comando

`duplex-service` fala com o serviço pelo D-Bus de sessão:

| Comando | O que faz |
|---|---|
| `status` | estado do serviço e dos aparelhos |
| `pair` | mostra o QR no terminal e pergunta o aceite |
| `send-text ID TEXTO`, `send-link ID URL`, `send-file ID ARQUIVO` | envia ao celular |
| `transfers`, `accept ID`, `reject ID`, `cancel ID` | lista e controla transferências |
| `revoke ID` | remove um pareamento |

## Dados

No computador, tudo fica em `~/.local/share/duplex/`:

- `identity/`: certificado e chave TLS do computador, legíveis só pelo seu usuário.
- `devices.db`: aparelhos pareados (só o hash de cada credencial), histórico de textos, links e transferências, e as preferências.

No celular, a credencial fica cifrada com uma chave do Android Keystore e não entra no backup. O histórico do celular fica só na memória. **Limpar histórico** apaga a lista do aparelho onde foi usado, mas não os arquivos recebidos.

Nada sai da rede local, e o conteúdo dos textos, links e arquivos não vai para o log. Modelo de ameaças: [docs/SECURITY.md](docs/SECURITY.md). Protocolo: [protocol/v1.md](protocol/v1.md).

## Desenvolvimento

Desktop:

```sh
.venv/bin/python -m pytest
```

Android (JDK 21 e Android SDK; ajuste os caminhos em `tools/env.sh`):

```sh
source tools/env.sh
cd android && ./gradlew :app:assembleDebug :app:testDebugUnitTest
```

Interoperabilidade: `tools/interop.sh` sobe o serviço num D-Bus privado e roda o cliente Kotlin (na JVM) contra ele, com pareamento, bateria, texto, arquivos nos dois sentidos e despareamento.

Interface sem abrir janela na sua sessão: `tools/broadway-session.sh` sobe serviço e UI num D-Bus privado, com a UI no navegador em `http://127.0.0.1:8085/`.

Mais detalhes no log do serviço: `DUPLEX_DEBUG=1`.

## Créditos

Desenvolvido com auxílio de ferramentas de IA.

Usa [aiohttp](https://github.com/aio-libs/aiohttp) (Apache-2.0), [cryptography](https://github.com/pyca/cryptography) (Apache-2.0 ou BSD), [python-qrcode](https://github.com/lincolnloop/python-qrcode) (BSD), [PyGObject](https://gitlab.gnome.org/GNOME/pygobject), GTK e libadwaita (LGPL-2.1+), [OkHttp](https://github.com/square/okhttp) (Apache-2.0), Jetpack Compose (Apache-2.0) e o leitor de código do Google Play Services. A captura usa só dados de teste.

## Licença

[MIT](LICENSE)
