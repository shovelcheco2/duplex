# Compatibilidade

Só aparece aqui o que foi realmente testado.

## Desktop

| Data | Distro | GNOME | Sessão | Python | GTK / libadwaita | aiohttp | OpenSSL | Resultado |
|---|---|---|---|---|---|---|---|---|
| 2026-12-18 | Ubuntu 26.04.1 LTS | 50.1 | Wayland | 3.14.4 | 4.22.4 / 1.9.1 | 3.14.5 | 3.5.5 | E0: testes automáticos e CLI no IP da rede local |
| 2026-12-18 | Ubuntu 26.04.1 LTS | 50.1 | Wayland | 3.14.4 | 4.22.4 / 1.9.1 | 3.14.5 | 3.5.5 | E1: 130 testes, interop com o cliente Kotlin, UI pelo Broadway, `instalar.sh` e serviço pelo systemd --user |

## Android

| Data | Aparelho | Android | Resultado |
|---|---|---|---|
| 2026-12-18 | POCO X8 Pro (HyperOS 4.0) | 17 (API 37) | APK debug: pareamento pelo código colado, ping de 5–7 ms no Wi-Fi, credencial mantida após fechar o app, revogação detectada, certificado errado recusado sem o pedido chegar ao PC. Leitor de QR não testado. |
| 2026-12-19 | POCO X8 Pro | 17 (API 37) | E1 completo, também no APK de release: leitor de QR, pareamento, bateria, foto pelo Compartilhar, texto, link e arquivo do PC (hash conferido) e despareamento pelo celular |
| 2026-12-19 | POCO X8 Pro | 17 (API 37) | Integração: link compartilhado cai direto na área de transferência do GNOME (extensão ativa após relogar), copiar no PC e colar no celular, receber com o app fechado |
| 2026-12-19 | POCO X8 Pro | 17 (API 37) | Descoberta: PC em outra porta achado em 2 s com a tela ligada e em sono profundo forçado (`deviceidle force-idle`); volta à porta padrão em 39 s |
| 2026-12-19 | POCO X8 Pro | 17 (API 37) | 0.3.0: arquivo do PC com a tela apagada chega 1,5 s após acender; Nautilus → celular com hash conferido. HyperOS não reabre o app após atualizar: abrir uma vez |

Build: JDK 21.0.13, Gradle 9.9.3, AGP 9.5.3, Kotlin 2.4.10, compileSdk 37.2.

## Rede

| Cenário | Resultado |
|---|---|
| Loopback (cliente Kotlin JVM contra o serviço) | ok |
| Wi-Fi doméstico, celular físico | ok (sem regra de firewall adicionada) |
| Hotspot do celular | pendente |
| Firewall ativo no desktop | pendente (o estado do ufw exige root para consultar) |
