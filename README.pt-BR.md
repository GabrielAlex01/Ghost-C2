*Read this in* [*English*](README.md)

# Ghost C2

Command \& Control + Stealer para demonstracoes de seguranca e laboratorios. Entrega um payload via BadUSB (RP2040), exfiltra dados para um receiver Docker blindado e disponibiliza um dashboard em tempo real para monitorar hosts comprometidos. Inclui regras de deteccao Wazuh e Suricata para que toda a cadeia de ataque seja visivel pelo lado defensivo.

> \*\*Aviso\*\*: Este projeto e destinado exclusivamente para testes de seguranca autorizados, educacao e ambientes de laboratorio controlados. O uso nao autorizado contra sistemas que voce nao possui ou nao tem permissao explicita para testar e ilegal e antiético. O autor nao se responsabiliza por uso indevido.

\---

## Arquitetura

```
┌─────────────┐        USB HID        ┌──────────────────┐
│   RP2040    │ ───────────────────►  │  Alvo (Windows)  │
│  (BadUSB)   │   Injecao de teclado  │  Executa stealer │
└─────────────┘                       └────────┬─────────┘
                                               │ HTTP :8443
                                               ▼
                                      ┌──────────────────┐
                                      │  Ghost C2 Server │
                                      │  (Docker)        │
                                      │  Dashboard + API │
                                      └────────┬─────────┘
                                               │
                                      ┌────────▼─────────┐
                                      │  Wazuh / Suricata│
                                      │  Camada Deteccao │
                                      └──────────────────┘
```

## Funcionalidades

**Agente Stealer (s.py)**

* Perfis e senhas WiFi (chcp 65001 + fallback XML)
* Senhas salvas do navegador (Chrome, Edge, Brave — compativel com ABE-v20)
* Captura de clipboard
* Captura de tela (screenshot)
* Enumeracao de processos em execucao
* Informacoes do sistema (hostname, usuario, MAC, IP interno/externo, privilegios)
* Exfiltracao de arquivos (qualquer arquivo do alvo)
* Reverse shell (PowerShell)
* Keylogger (GetAsyncKeyState com deteccao de borda)
* Dump SAM/SYSTEM via esentutl.exe (VSS) com fallback reg save
* Persistencia via Registry Run key + launcher VBS
* Reconexao automatica com intervalo de beacon

**Dashboard (app.py)**

* Visao geral de dispositivos em tempo real com status ONLINE/OFFLINE
* Arvore expansivel para redes WiFi (agrupadas por host)
* Gerenciador de arquivos e exfiltracao
* Terminal de reverse shell
* Controles do keylogger (Start, Unlock Monitor 90s, Stop, Clear Log)
* Dump de credenciais (apenas sessoes elevadas)
* Badges de privilegio: `ELEVATED` / `LOCAL`
* Tokens de sessao HMAC, rate limiting, protecao contra IDOR
* Layout responsivo (mobile/tablet/desktop)

**Payloads BadUSB (RP2040)**

* `code\_stealth.py` — Execucao via Win+R, sem elevacao
* `code\_elevated.py` — Win+X + bypass UAC para shell admin
* Suporte a layout ABNT2
* Configuravel para NOTEBOOK ou DESKTOP

**Regras de Deteccao**

* Regras Wazuh para persistencia, exfiltracao, atividade de shell, dump de credenciais
* Regras Suricata para trafego de beacon C2, padroes de exfiltracao, reverse shell

## Estrutura do Projeto

```
Ghost-C2/
├── README.md
├── README.pt-BR.md
├── rp2040/
│   ├── boot.py                 # Inicializacao USB HID
│   ├── code\_stealth.py         # Payload BadUSB (sem elevacao)
│   ├── code\_elevated.py        # Payload BadUSB (Win+X + UAC)
│   └── s.py                    # Agente stealer
├── vps-receiver/
│   ├── .env                    # Variaveis de ambiente pre-configuradas
│   ├── docker-compose.yml      # Container blindado
│   └── receiver/
│       ├── Dockerfile          # python:3.11-alpine, sem shell
│       └── app.py              # Servidor C2 + dashboard
├── cleanup/
│   └── cleanup.ps1             # Script de remocao completa do alvo
└── detection/
    ├── wazuh\_rules.xml         # Regras de deteccao Wazuh
    └── suricata\_rules.rules    # Regras IDS Suricata
```

## Pre-requisitos

* Docker e Docker Compose
* Servidor Linux (Ubuntu 22.04+ recomendado)
* Placa RP2040 com CircuitPython (para entrega via BadUSB)
* Biblioteca Adafruit HID no RP2040
* Maquina alvo Windows 10/11 (para testes em laboratorio)

## Instalacao

### 1\. Clonar o repositorio

```bash
git clone https://github.com/GabrielAlex01/Ghost-C2.git
cd Ghost-C2
```

### 2\. Configurar o ambiente

Edite `vps-receiver/.env` com suas chaves:

```bash
nano vps-receiver/.env
```

|Variavel|Descricao|Padrao|
|-|-|-|
|`API\_KEY`|Chave de autenticacao do stealer|pre-gerada|
|`DASHBOARD\_KEY`|Chave da API do dashboard|pre-gerada|
|`ADMIN\_USER`|Usuario de login do dashboard|`admin`|
|`ADMIN\_PASS`|Senha de login do dashboard|`gh0st`|
|`RATE\_LIMIT\_MAX`|Maximo de requisicoes por janela|`60`|
|`LOGIN\_RATE\_LIMIT`|Maximo de tentativas de login por janela|`5`|
|`RATE\_LIMIT\_WINDOW`|Janela do rate limit em segundos|`60`|
|`SESSION\_SECRET`|Chave de assinatura de sessao (auto-gerada se vazio)|*(vazio)*|

### 3\. Deploy com Docker

```bash
cd vps-receiver
sudo docker compose up -d --build
```

Verificar:

```bash
sudo docker ps
# container ghost-c2 deve estar rodando
curl http://localhost:8443/health
# deve retornar {"status":"ok"}
```

### 4\. Configurar o stealer

Edite `rp2040/s.py` e defina o IP do seu servidor:

```python
RECEIVER\_IP = "IP\_DO\_SEU\_SERVIDOR"
RECEIVER\_PORT = "8443"
```

### 5\. Preparar o RP2040

1. Copie `boot.py` para a raiz do RP2040
2. Escolha um payload:

   * `code\_stealth.py` para execucao padrao (sem elevacao)
   * `code\_elevated.py` para elevacao admin (Win+X + UAC)
3. Defina `DEVICE\_TYPE` no payload elevado (`"NOTEBOOK"` ou `"DESKTOP"`)
4. Renomeie o payload escolhido para `code.py`
5. Copie `code.py` e `s.py` para o RP2040

### 6\. Acessar o dashboard

Abra `http://IP\_DO\_SEU\_SERVIDOR:8443` no navegador e faca login com as credenciais do `.env`.

## Blindagem do Container

O container Docker roda com:

* `read\_only: true` — filesystem somente leitura
* `no-new-privileges` — impede escalacao de privilegios
* `cap\_drop: ALL` — remove todas as capabilities Linux
* `mem\_limit: 128m` — limite de memoria
* `pids\_limit: 30` — limite de processos
* Sem shell, sem SSH, sem wget, sem netcat dentro do container

## Seguranca

Toda comunicacao entre o stealer e o servidor C2 e autenticada e protegida:

* **API\_KEY** — toda requisicao do stealer inclui essa chave no header `X-API-Key`; o servidor rejeita qualquer requisicao sem chave valida
* **DASHBOARD\_KEY** — chave separada para endpoints da API do dashboard, isolando o trafego do stealer das operacoes do painel
* **Tokens de Sessao** — tokens assinados com HMAC-SHA256 com expiracao de 24 horas, armazenados como cookies `httponly` + `SameSite=Strict` para prevenir XSS e CSRF
* **SESSION\_SECRET** — chave de assinatura dos tokens de sessao; gerada automaticamente na primeira execucao se deixada vazia no `.env`
* **Rate Limiting** — limites configuraveis por janela tanto para requisicoes da API (`RATE\_LIMIT\_MAX`) quanto para tentativas de login (`LOGIN\_RATE\_LIMIT`), prevenindo forca bruta
* **Protecao IDOR** — endpoints de download de arquivos validam a propriedade do dispositivo, bloqueando acesso entre dispositivos

As chaves vem pre-geradas no `.env` e devem ser alteradas antes de qualquer deploy fora de um laboratorio local.

## Mapeamento MITRE ATT\&CK

|Tecnica|ID|Descricao|
|-|-|-|
|Replicacao via Midia Removivel|T1091|Entrega de payload via BadUSB|
|Interpretador de Comandos: PowerShell|T1059.001|Execucao do stealer e reverse shell|
|Interpretador de Comandos: Windows Command Shell|T1059.003|Execucao de payload via cmd|
|Autostart na Inicializacao: Registry Run Keys|T1547.001|Persistencia via Registry Run|
|Abuso de Controle de Elevacao: Bypass UAC|T1548.002|Win+X + bypass UAC (payload elevado)|
|Credenciais de Armazenamento: Navegadores|T1555.003|Senhas salvas do navegador|
|Credenciais Nao Protegidas: Senhas WiFi|T1552.001|Extracao de perfis WiFi|
|Exfiltracao pelo Canal C2|T1041|Dados enviados ao C2 via HTTP|
|Protocolo de Camada de Aplicacao: HTTP|T1071.001|Comunicacao C2 via HTTP|
|Ocultar Artefatos: Janela Oculta|T1564.003|Stealer roda em janela oculta|
|Captura de Input: Keylogging|T1056.001|Keylogger GetAsyncKeyState|
|Dump de Credenciais do SO: SAM|T1003.002|Dump SAM/SYSTEM via esentutl|

## Limpeza

Execute `cleanup/cleanup.ps1` na maquina alvo como Administrador para remover todos os rastros:

```powershell
powershell -ExecutionPolicy Bypass -File cleanup.ps1
```

O script remove:

* Processo e arquivos do stealer
* Chaves de persistencia no Registry
* Launcher VBS
* Historico de comandos PowerShell

## Solucao de Problemas

|Problema|Solucao|
|-|-|
|Build do Docker falha com erro DNS|Verifique `/etc/resolv.conf` — adicione `nameserver 8.8.8.8` ou `1.1.1.1`|
|Container encerra imediatamente|Execute `docker logs ghost-c2` para verificar conflito de porta ou variaveis faltando|
|Senhas WiFi vazias em algumas maquinas|Verifique se o alvo tem perfis WiFi salvos; redes corporativas com 802.1X nao tem senha local|
|Dashboard mostra dispositivo OFFLINE|Alvo pode ter perdido rede ou processo do stealer foi encerrado; verifique intervalo de beacon|
|Dump SAM falha|Requer sessao elevada; Defender pode bloquear `esentutl.exe` em alguns builds|
|Comando `docker-compose` nao encontrado|No Ubuntu 22.04+ use `docker compose` (sem hifen)|

## Licenca

Este projeto e fornecido exclusivamente para fins educacionais e testes de seguranca autorizados.

## Autor

**Gabriel Alex** — [github.com/GabrielAlex01](https://github.com/GabrielAlex01)

