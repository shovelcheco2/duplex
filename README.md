# Duplex

[![Versão](https://img.shields.io/github/v/release/shovelcheco2/duplex?label=vers%C3%A3o)](https://github.com/shovelcheco2/duplex/releases/latest)
[![Plataforma](https://img.shields.io/badge/plataforma-GNOME%20%2B%20Android%2014%2B-informational)](#requisitos)
[![Licença](https://img.shields.io/badge/licen%C3%A7a-MIT-green)](LICENSE)

Duplex liga um celular Android a um computador Linux com GNOME pela rede local. Copiou num, cola no outro. Uma foto compartilhada no celular aparece em Imagens/Duplex no computador, e um arquivo do Nautilus vai para o celular com um clique direito. Tudo é cifrado ponta a ponta, sem conta, nuvem ou telemetria.

O envio acontece pelos menus que você já usa: Compartilhar no Android, clique direito no Arquivos, Ctrl+C e Ctrl+V. O app serve para conferir a conexão e a bateria e para achar o que passou de um lado para o outro.

![Janela do Duplex no computador: painel de conexão com o POCO X8 Pro conectado e 76% de bateria carregando, botões Arquivo, Texto e Link e o registro do dia com fotos recebidas, um PDF sendo enviado, um link e um vídeo aguardando aceite](docs/janela.png)

- Área de transferência comum: copie no computador e cole no celular, e o contrário
- Compartilhar → Duplex em qualquer app do Android manda direto para o computador, sem abrir nada
- Clique direito no Arquivos → **Enviar para** o celular
- Vários computadores e celulares: pareou um aparelho novo com qualquer um, todos passam a conhecê-lo
- Fora de casa pelo Tailscale, sem servidor nosso
- Fotos e vídeos em Imagens/Duplex, nos dois lados, aceitos sem perguntar
- O que o computador mandar com a tela do celular apagada chega quando ela acender
- Bateria do celular na janela do computador
- Aviso no computador quando a bateria do celular fica baixa ou termina de carregar
- Opcional: notificações dos apps escolhidos aparecem no computador, com a foto do contato; fechar de um lado fecha do outro e dá para responder pelo computador
- Histórico guardado nos dois lados; apagar um item de um lado apaga do outro
- Opcional: links e arquivos mandados do celular abrem sozinhos no computador
- Opcional: bloco nas configurações rápidas do Android que mostra a conexão e reconecta com um toque
- Em qualquer Wi-Fi onde os dois estiverem, eles se acham sozinhos, sem parear de novo
- Pareamento por QR, uma vez só

| Celular | Preferências no computador |
|---|---|
| ![App Android com o painel de conexão, botões de envio, ajustes e o registro com fotos recebidas](docs/celular.png) | ![Preferências do Duplex no computador: receber sem perguntar, pastas de fotos e de outros arquivos, pausa, identidade e desparear](docs/preferencias.png) |

## Instalação

```sh
curl -fsSL https://raw.githubusercontent.com/shovelcheco2/duplex/main/instalar.sh | bash
```

O script instala tudo em `~/.local`, sem `sudo`: o app no menu, o serviço de usuário do systemd (inicia com a sessão), a extensão do GNOME Shell da área de transferência, o item do Nautilus e um ambiente Python próprio. A extensão passa a funcionar no login seguinte. Do repositório clonado, o mesmo vale com `./instalar.sh`.

Para o item **Enviar para** aparecer direto no clique direito do Arquivos, abra Preferências no Duplex e toque em **Instalar** (Ubuntu e Debian; pede a senha do computador e instala o `python3-nautilus`). Sem esse pacote, ele fica em clique direito → Scripts → Enviar com Duplex.

No celular, baixe o `duplex-X.Y.Z.apk` da [última release](https://github.com/shovelcheco2/duplex/releases/latest) e instale. O Android pede para permitir apps de fora da Play Store. Ao atualizar, abra o app uma vez: alguns sistemas, como o HyperOS, não o reabrem sozinhos.

Para rodar sem instalar, a partir do repositório:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install aiohttp qrcode
PYTHONPATH=desktop .venv/bin/python -m duplex_service serve &
PYTHONPATH=desktop .venv/bin/python -m duplex_ui
```

Desinstalar: `./instalar.sh --remover`.

### Requisitos

- Computador: Python 3.12 ou mais novo, PyGObject com GTK 4 e libadwaita 1.5 ou mais novo, `python3-cryptography` e `python3-venv`. GNOME Shell 46 a 50 para a área de transferência comum. Testado no Ubuntu 26.04.1 com GNOME 50.1 em Wayland.
- Android 14 ou mais novo. Testado num POCO X8 Pro com Android 17 (HyperOS). O leitor de QR usa o Google Play Services; sem ele, dá para colar o código.
- Os dois na mesma rede, com o `avahi-daemon` rodando no computador (padrão no Ubuntu).

Detalhes em [docs/compatibility.md](docs/compatibility.md).

### Limitações

- Redes que isolam os aparelhos entre si (comuns em hotel, hospital, faculdade e Wi-Fi de visitante) não deixam os dois se verem. Nesse caso, ligue o roteador do celular e conecte o computador nele.
- O celular fica conectado só com a tela acesa, para poupar bateria. A exceção são as [notificações](#notificações-no-computador). O que chegar com a tela apagada espera no computador: a área de transferência por 10 minutos, arquivos, textos e links por 24 horas. Com o app fechado, o Android exige um aviso fixo de "Ficar conectado", que pode ser ocultado nas configurações de notificação.
- O Android não deixa nenhum app ler o que você copia em segundo plano. Do celular para o computador, use o bloco **Enviar copiado** das configurações rápidas, o botão **Copiado** no app ou Compartilhar → Duplex.
- Conteúdo que gerenciadores de senha marcam como senha não sai do computador.
- Fora da rede local, só pelo Tailscale: com ele ligado nos aparelhos, o Duplex usa o endereço do Tailscale quando não acha o outro na rede.
- Dois grupos não se juntam. Pareie um aparelho novo primeiro com um que já está no grupo; se ele for pareado antes com um computador que ainda não tem grupo, os dois formam um grupo separado.
- Com firewall ligado, libere a porta 41730 para a sua rede, por exemplo: `sudo ufw allow from 192.168.0.0/16 to any port 41730 proto tcp`.

## Uso

### Parear

No computador, abra o Duplex e clique em **Parear**. No celular, abra o Duplex, toque em **Escanear código** e confira o nome do computador. O computador pergunta se o aparelho é o seu; aceite só se for. Depois disso, não é preciso parear de novo, nem ao trocar de rede.

### Vários aparelhos

Os aparelhos que você pareia formam um grupo. Pareou um celular ou computador novo com qualquer aparelho do grupo, os outros passam a conhecê-lo, sem parear de novo:

- Um celular fala com todos os computadores do grupo ao mesmo tempo. No app, os outros computadores aparecem embaixo do atual; tocar num deles mostra o dele. **Adicionar computador** pareia mais um.
- O Compartilhar do Android tem um atalho para cada computador. O que vem de fora do app sem escolher computador vai para o que está em uso (o que você mexeu nos últimos 2 minutos, com a tela desbloqueada).
- As notificações do celular aparecem com balão só no computador em uso; nos outros entram direto na lista. Fechar ou responder em qualquer um vale para todos.
- Os computadores do grupo trocam texto, links, área de transferência e arquivos entre si, como com o celular. No Arquivos, **Enviar para** tem um item por aparelho; na janela, **ENVIAR PARA** aparece quando há mais de um.
- Desparear um aparelho em qualquer lugar tira ele do grupo inteiro.

Com o Tailscale ligado, o computador escuta também no endereço do Tailscale, e os outros aparelhos o alcançam por ele fora de casa.

### Enviar e receber

- **Copiar e colar:** copiou no computador, cola no celular. No celular, copie e toque em **Enviar copiado** nas configurações rápidas (adicione o bloco pelo lápis do painel). Texto ou link compartilhado também cai na área de transferência do computador.
- **Do celular:** em qualquer app, Compartilhar → **Duplex**. O atalho com o nome do computador aparece na linha de cima.
- **Do computador:** clique direito no arquivo ou na pasta → **Enviar para** o celular, ou **Arquivo**, **Texto** e **Link** na janela. Uma pasta vai como os arquivos que tem dentro (até 500, sem os ocultos).
- **Onde fica:** fotos e vídeos vão para Imagens/Duplex, e o resto para Downloads (no celular, Downloads/Duplex). As pastas do computador se mudam nas Preferências. Um arquivo nunca substitui outro com o mesmo nome: o Duplex acrescenta um número.

Várias fotos de uma vez viram uma só notificação no computador, com **Mostrar na pasta**.

### Imagens copiadas

Desligado por padrão. Com a opção ligada, uma captura de tela, imagem ou arquivo PNG ou JPEG copiado num computador (um por vez, até 20 MB) pode ser colada nos outros aparelhos, sem ser salva como arquivo recebido:

- **No celular:** ligue **Ajustes → Imagens copiadas** no app. Para colar, segure o dedo no campo de texto e toque em **Colar**; o app onde você cola precisa aceitar imagens. Com essa opção, uma foto compartilhada do celular também fica pronta para colar no computador.
- **Entre computadores:** ligue **Preferências → Imagens copiadas entre os computadores** nos dois.

Quando o que foi copiado tem texto e imagem, como células de uma planilha, vai o texto.

### Abrir direto no computador

Desligado por padrão. Ligue em **Ajustes → Abrir no computador o que eu enviar**, no app do celular. A partir daí, o que você mandar pelo app ou pelo Compartilhar abre sozinho no computador: links no navegador, e fotos, vídeos, áudios, PDFs e textos no app padrão. Se mandar vários arquivos de uma vez, abre a pasta. O que você copia continua só indo para a área de transferência. Programas, scripts e qualquer outro tipo de arquivo nunca abrem sozinhos: ficam na pasta e na notificação.

### Bloco de conexão

Também desligado por padrão. Em **Ajustes → Bloco nas configurações rápidas**, o Android pergunta se pode adicionar o bloco **Duplex** ao painel. Ele fica aceso com o celular conectado e apagado sem conexão; tocar nele reconecta, inclusive depois que a economia de bateria fechou o app. Desligar a opção tira o bloco do painel. Se o sistema fechar o Duplex com frequência, abra **⋮ → Funcionar em segundo plano**: ali estão os atalhos para tirar a restrição de bateria e, em celulares Xiaomi, ligar o início automático. Na primeira vez, o app mostra um aviso no topo com o mesmo atalho, que some quando a bateria fica sem restrições ou ao tocar em **Não mostrar mais**.

### Aviso de bateria

Desligado por padrão. Com **Ajustes → Avisar no computador sobre a bateria**, o computador avisa quando o Android considera a bateria do celular baixa (e ele não está carregando) e quando a carga termina na tomada. O aviso some quando deixa de valer. **Avisos de bateria no Não perturbe**, ligada por padrão, faz o aviso aparecer mesmo com o Não perturbe do GNOME ligado.

### Notificações no computador

Desligado por padrão. Ligar **Ajustes → Notificações no computador** abre a tela do Android para dar ao Duplex acesso às notificações. Nada vai para o computador até você escolher os apps em **Escolher apps**; a lista mostra os apps que já notificaram desde que a opção foi ligada. Para cada app:

| Opção | O que faz |
| --- | --- |
| Esconder o conteúdo | O computador mostra só "Nova notificação" e o ícone do app, sem título, texto ou foto |
| Fechar e responder pelo computador | Fechar no computador fecha no celular, e o botão **Responder** aparece nos apps que aceitam resposta. Desligada, a notificação no computador é só para ver |
| Aparecer no Não perturbe | Com o Não perturbe do GNOME ligado, a notificação aparece no topo por alguns segundos e depois fica na lista |

Com a tela do celular apagada, uma notificação dos apps escolhidos conecta o celular por cerca de um minuto, o bastante para ela chegar e você responder. Depois disso, a resposta só vai com a tela acesa. Precisa de **Ficar conectado** ligado; se o computador estiver fora do alcance, a notificação não é mandada mais tarde.

**Responder** abre uma janela pequena com a mensagem: Enter envia, Shift+Enter quebra a linha e Esc cancela. A resposta vai pelo próprio campo de resposta da notificação no celular, e a janela só fecha quando o celular confirma; se não der, ela avisa o motivo e mantém o texto.

Abrir ou dispensar a notificação no celular tira ela do computador. Notificações fixas (música, download, "Ficar conectado") não vão. As que o app marca como secretas aparecem sempre como "Nova notificação".

### Janela e app

Os dois mostram o mesmo painel: o aparelho do outro lado, se está conectado e o endereço na rede. O computador mostra também a bateria do celular. Abaixo vem o registro de tudo que passou, separado por dia. Cada linha tem hora, sentido, miniatura da foto ou tipo do arquivo, onde foi salvo e tamanho, com botões para abrir, mostrar na pasta ou copiar.

O registro fica guardado nos dois aparelhos. Para apagar um item, use a lixeira na linha (computador) ou toque e segure na linha (celular); **Limpar histórico** fica no menu. Os dois pedem confirmação, e o que for apagado de um lado some do outro, mesmo que o outro esteja desconectado na hora: a exclusão é aplicada quando ele voltar. Apagar do histórico não apaga o arquivo recebido.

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
| `clip [TEXTO]` | põe o texto (ou a entrada padrão) na área de transferência do celular |
| `send ARQUIVO…` | envia arquivos ao celular pareado |
| `send-text ID TEXTO`, `send-link ID URL`, `send-file ID ARQUIVO` | envia a um aparelho específico |
| `transfers`, `accept ID`, `reject ID`, `cancel ID` | lista e controla transferências |
| `history`, `forget [ID…]` | lista textos e links; apaga itens do histórico aqui e no celular (sem ID, limpa tudo) |
| `revoke ID` | remove um pareamento |

### Outros apps

Outros apps, como o [Nexo](https://github.com/shovelcheco2/nexo), mandam arquivos, textos e links ao celular pelo D-Bus de sessão, no objeto `/io/github/shovelcheco2/Duplex/Share` do nome `io.github.shovelcheco2.Duplex.Service`, interface `io.github.shovelcheco2.Duplex.Share1`. Essa interface é estável; a que a janela usa pode mudar. O celular continua pedindo o aceite de cada arquivo, salvo se você ligou o aceite automático, e quem chama não vê credencial nem onde o arquivo foi salvo. Detalhes em [protocol/share1.md](protocol/share1.md).

```sh
gdbus call --session -d io.github.shovelcheco2.Duplex.Service -o /io/github/shovelcheco2/Duplex/Share \
    -m io.github.shovelcheco2.Duplex.Share1.SendFiles "['file:///caminho/foto.jpg']" "" "{}"
```

## Privacidade

- Nada sai dos seus aparelhos: tudo vai pela rede local ou pelo Tailscale. Não há conta, servidor ou telemetria.
- Cada aparelho tem uma chave própria; a lista do grupo é assinada por quem admitiu cada aparelho, e um aparelho só aceita entrada de quem tem assinatura válida de um membro.
- A conexão é TLS com o certificado do computador fixado no pareamento. O celular confere a identidade antes de mandar qualquer coisa, inclusive quando acha o computador num endereço novo.
- O conteúdo de textos, links e arquivos não vai para o log.
- Notificações espelhadas ficam só na memória do computador enquanto estão na tela; não vão para o disco nem para o log.

No computador, tudo fica em `~/.local/share/duplex/`:

- `identity/`: certificado e chave TLS, legíveis só pelo seu usuário.
- `devices.db`: aparelhos pareados (só o hash de cada credencial), o histórico e as preferências.
- `group.json`: a lista assinada do grupo (chaves públicas, nomes e endereços).
- `peers.json`: as credenciais que este computador recebeu dos outros computadores do grupo, legíveis só pelo seu usuário.

No celular, a credencial fica cifrada com uma chave do Android Keystore e não entra no backup. O histórico do celular fica só na memória. **Limpar histórico** apaga a lista do aparelho em que foi usado, mas não os arquivos recebidos.

Modelo de ameaças: [docs/SECURITY.md](docs/SECURITY.md). Protocolo: [protocol/v1.md](protocol/v1.md).

## Desenvolvimento

Computador:

```sh
.venv/bin/python -m pytest
```

Android (JDK 21 e Android SDK; ajuste os caminhos em `tools/env.sh`):

```sh
source tools/env.sh
cd android && ./gradlew :app:assembleDebug :app:testDebugUnitTest
```

- `tools/interop.sh` sobe o serviço num D-Bus privado e roda o cliente Kotlin (na JVM) contra ele: pareamento, bateria, texto, área de transferência, arquivos nos dois sentidos e despareamento.
- `tools/broadway-session.sh` sobe serviço e janela num D-Bus privado, com a janela no navegador em `http://127.0.0.1:8085/`.
- Log detalhado do serviço: `DUPLEX_DEBUG=1`.

## Créditos

Desenvolvido com auxílio de ferramentas de IA.

Usa [aiohttp](https://github.com/aio-libs/aiohttp) (Apache-2.0), [cryptography](https://github.com/pyca/cryptography) (Apache-2.0 ou BSD), [python-qrcode](https://github.com/lincolnloop/python-qrcode) (BSD), [PyGObject](https://gitlab.gnome.org/GNOME/pygobject), GTK e libadwaita (LGPL-2.1+), [OkHttp](https://github.com/square/okhttp) (Apache-2.0), Jetpack Compose (Apache-2.0) e o leitor de código do Google Play Services. Fontes [Lexend](https://github.com/googlefonts/lexend) e [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono), ambas sob a SIL Open Font License 1.1 (texto em `desktop/duplex_ui/fonts/`).

As capturas usam dados de teste e fotos da NASA em domínio público, tiradas do Wikimedia Commons: *The Blue Marble* (Apollo 17, 1972), *Pillars of Creation* (Hubble, 2014) e *Hubble Ultra Deep Field* (2004).

## Licença

[MIT](LICENSE)
