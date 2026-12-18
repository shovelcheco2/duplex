# Duplex

[![Plataforma](https://img.shields.io/badge/plataforma-GNOME%20%2B%20Android-informational)](#requisitos)
[![Licença](https://img.shields.io/badge/licen%C3%A7a-MIT-green)](LICENSE)

Duplex conecta um celular Android a um computador Linux com GNOME pela rede local, sem conta, servidor externo ou telemetria. O objetivo é trocar textos, links e arquivos entre os dois com uma interface própria nos dois lados.

O projeto está no começo (marco E0). Por enquanto, ele só pareia o celular com o computador de forma segura e testa a conexão. Ainda não há troca de conteúdo nem interface gráfica no desktop.

<!-- Captura: ainda não há. Entra quando existir a interface do E1. -->

- Parear por QR code, sem criar conta
- Conexão cifrada, com o certificado do computador conferido pelo QR
- Aceite do pareamento no computador
- Despareamento pelo computador; no celular, Esquecer apaga a credencial local

## Instalação

Ainda não há instalador nem release. Para rodar do repositório:

```sh
git clone https://github.com/shovelcheco2/duplex.git
cd duplex
python3 -m venv --system-site-packages .venv
.venv/bin/pip install aiohttp qrcode
```

O app Android é compilado a partir de `android/` (ver [Desenvolvimento](#desenvolvimento)).

### Requisitos

- Desktop: Python 3.12 ou mais novo, `cryptography` (pacote `python3-cryptography`), `aiohttp` e `qrcode`. Testado no Ubuntu 26.04.1 com GNOME 50.1 em Wayland.
- Android 14 ou mais novo, com Google Play Services para o leitor de QR. Sem Play Services, dá para colar o código.
- Os dois aparelhos na mesma rede local, sem isolamento de clientes no roteador.

Detalhes em [docs/compatibility.md](docs/compatibility.md).

## Uso

No computador:

```sh
PYTHONPATH=desktop .venv/bin/python -m duplex_service serve --pair
```

O serviço escuta no IP da rede local, na porta 41730, e mostra um QR válido por 2 minutos. No celular, abra o Duplex, toque em **Escanear código**, confira o nome do computador e toque em **Parear**. Depois, aceite o pedido no terminal. A partir daí, **Testar conexão** mostra o tempo de resposta.

Outros comandos:

| Comando | O que faz |
|---|---|
| `serve [--pair] [--host IP] [--port N] [--name NOME]` | inicia o serviço; `--pair` abre a janela de pareamento |
| `devices` | lista os dispositivos pareados |
| `revoke ID` | remove um pareamento |
| `client-pair CÓDIGO` / `client-ping` | cliente de referência, para testar sem o celular |

Se o celular não alcançar o computador, verifique se o firewall libera a porta 41730/TCP na rede local. O Duplex não altera o firewall.

## Dados

Tudo fica em `~/.local/share/duplex/` (ou em `$XDG_DATA_HOME/duplex/`):

- `identity/`: certificado e chave TLS do computador. A chave fica legível só pelo seu usuário.
- `devices.db`: dispositivos pareados, guardando só o hash de cada credencial.

No celular, a credencial fica cifrada com uma chave do Android Keystore e não entra no backup. Nada sai da rede local. Modelo de ameaças e limitações: [docs/SECURITY.md](docs/SECURITY.md). Protocolo: [protocol/v1.md](protocol/v1.md).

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

Interoperabilidade (sobe o serviço Python e roda o cliente Kotlin contra ele):

```sh
source tools/env.sh && tools/interop.sh
```

Para ver mais detalhes no log do serviço: `DUPLEX_DEBUG=1`.

### Como validar no celular

1. Libere a porta, se houver firewall: `sudo ufw allow from 192.168.0.0/16 to any port 41730 proto tcp` (ajuste a faixa da sua rede).
2. Instale o APK: `adb install -r android/app/build/outputs/apk/debug/app-debug.apk`.
3. No computador: `PYTHONPATH=desktop .venv/bin/python -m duplex_service serve --pair`.
4. No celular: escaneie, confira o nome, toque em Parear e aceite no terminal com `s`.
5. Toque em **Testar conexão**: deve aparecer "Resposta de … em N ms".
6. Em outro terminal: `PYTHONPATH=desktop .venv/bin/python -m duplex_service devices` e `revoke ID`. No celular, **Testar conexão** deve avisar que o celular foi desconectado e voltar à tela de pareamento.
7. Pin errado: com `serve --pair` rodando, copie o código `duplex://` do terminal, troque o primeiro caractere depois de `fp=` e cole no celular. Ele deve recusar com "O certificado do computador não confere", e o QR original deve continuar funcionando.

## Créditos

Desenvolvido com auxílio de ferramentas de IA.

Bibliotecas: [aiohttp](https://github.com/aio-libs/aiohttp) (Apache-2.0), [cryptography](https://github.com/pyca/cryptography) (Apache-2.0/BSD), [python-qrcode](https://github.com/lincolnloop/python-qrcode) (BSD), [OkHttp](https://github.com/square/okhttp) (Apache-2.0), Jetpack Compose e AndroidX (Apache-2.0), Google code scanner (termos do Google Play Services).

## Licença

[MIT](LICENSE)
