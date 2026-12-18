# Compatibilidade

Só aparece aqui o que foi realmente testado.

## Desktop

| Data | Distro | GNOME | Sessão | Python | GTK / libadwaita | aiohttp | OpenSSL | Resultado |
|---|---|---|---|---|---|---|---|---|
| 2026-12-18 | Ubuntu 26.04.1 LTS | 50.1 | Wayland | 3.14.4 | 4.22.4 / 1.9.1 (não usados no E0) | 3.14.5 | 3.5.5 | testes automáticos, CLI em 127.0.0.1 e no IP da rede local |

## Android

| Data | Aparelho | Android | Resultado |
|---|---|---|---|
| — | — | — | APK debug compilado (minSdk 34, targetSdk 36); ainda não instalado em aparelho |

Build: JDK 21.0.13, Gradle 9.9.3, AGP 9.5.3, Kotlin 2.4.10, compileSdk 37.2.

## Rede

| Cenário | Resultado |
|---|---|
| Loopback (cliente Kotlin JVM contra o serviço) | ok |
| Wi-Fi doméstico, celular físico | pendente |
| Hotspot do celular | pendente |
| Firewall ativo no desktop | pendente (o estado do ufw exige root para consultar) |
