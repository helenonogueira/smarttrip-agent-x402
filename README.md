# ✈️ SmartTrip Agent

**Planeje viagens com inteligência artificial. Pague somente pelas informações necessárias, dentro do limite que você autoriza.**

![Python](https://img.shields.io/badge/Python-3.12-blue) ![Node](https://img.shields.io/badge/Node.js-24-green) ![React](https://img.shields.io/badge/React-TypeScript-blue) ![x402](https://img.shields.io/badge/x402-v2-purple) ![Network](https://img.shields.io/badge/Base-Sepolia-blue) ![Tests](https://img.shields.io/badge/Buyer-1133%20tests-brightgreen) ![Coverage](https://img.shields.io/badge/Coverage-92.22%25-brightgreen)

Projeto individual da Fellowship AI/R — Agentic Payments, trilha de Viagens.

[Experimente localmente](#execução-local) · [Cenários](#cenários-de-utilização) · [Arquitetura](docs/architecture.md) · [Segurança](docs/security.md)

## Por que SmartTrip?

<img width="1892" height="894" alt="tela agente de viagens" src="https://github.com/user-attachments/assets/8f8da33c-c27b-4dce-8f22-1fb67195f763" />


Um roteiro pode parecer perfeito até que uma sessão esteja indisponível ou o deslocamento torne impossível chegar a tempo. Consultar todas as fontes também tem custo. O SmartTrip combina planejamento com IA e aquisição seletiva de informações por micropagamentos: o agente decide **o que consultar**, enquanto o backend decide **se pode pagar**.

O Seller comercializa informações turísticas; o Buyer utiliza Strands Agents e Amazon Bedrock para avaliar ofertas e elaborar recomendações. O usuário autoriza previamente um teto de gastos e acompanha o consumo no dashboard autenticado.

> Demonstração funcional local com serviços AWS integrados. Dados turísticos fictícios; pagamentos em USDC de teste na Base Sepolia, sem valor monetário real. Não há reserva ou compra real de ingressos.

## Cenários de utilização

### 1. Explore Salvador sem pagar por consultas

**Pedido:** Planeje um dia no Pelourinho e no Mercado Modelo para quatro pessoas, priorizando atrações gratuitas.

**Limite:** 0,00 USDC.

**Resultado observado:** tarefa concluída, roteiro apresentado, consumo e reservas pendentes iguais a zero.

<img width="792" height="731" alt="- 34-07-smarttrip-free-recommendation png" src="https://github.com/user-attachments/assets/542cd53a-153d-442a-a500-2625214611d5" />




### 2. Quando informação adicional faz diferença

**Pedido:** Planeje um passeio de barco em Salvador para quatro pessoas em 20/12/2026, saindo do Mercado Modelo às 14h, de carro, com R$ 400 para ingressos. Considere horários, disponibilidade e deslocamento.

**Limite:** 0,05 USDC.

O agente pode consultar bilheteria (0,03 USDC) e mobilidade (0,02 USDC), ou selecionar outras ofertas conforme a necessidade. Na avaliação com Bedrock real e pagamentos simulados, a consulta de mobilidade permitiu descartar a sessão das 14h30 e recomendar a das 16h, por R$ 360 para quatro pessoas. Na integração local, o facilitador reportou liquidações bem-sucedidas de agenda e mobilidade; a associação dos hashes a cada tarefa ainda precisa ser conferida.

<img width="880" height="838" alt="34-14-smarttrip-paid-recommendation" src="https://github.com/user-attachments/assets/afeac6e9-09a9-47b5-92ab-8c620b3a7699" />

### 3. O agente não pode gastar além do autorizado

Repita o pedido anterior com limite de 0,03 USDC. Se a bilheteria consumir todo o limite, a consulta de mobilidade deve ser bloqueada antes da assinatura. Outra combinação possível é agenda + mobilidade. A escolha é dinâmica; o teto é determinístico.

A avaliação simulada confirmou o respeito ao limite. Os logs da integração local também registraram requisições HTTP 402 sem assinatura posterior no trecho apresentado, mas não comprovam isoladamente o motivo do bloqueio nem o consumo por tarefa.

<!-- Inserir screenshot real: ![Proteção financeira](docs/evidence/34-18-smarttrip-insufficient-budget-control.png) -->

## Arquitetura em execução local

```mermaid
flowchart LR
    U[Usuário] --> F[React + Vite]
    F <-->|Login| C[Amazon Cognito]
    F -->|Access token| A[Buyer API FastAPI]
    A --> G[Strands Agent]
    G --> B[Amazon Bedrock]
    G --> P[Serviço de pagamento]
    P --> D[(SQLite local)]
    P --> K[AWS KMS]
    P --> S[Seller Express x402]
    S --> X[Facilitador x402]
    X --> N[Base Sepolia]
```

| Camada | Tecnologia |
|---|---|
| Interface | React, TypeScript, Vite, Amplify |
| Buyer | Python 3.12, FastAPI, Strands Agents, Bedrock |
| Seller | Node.js 24, TypeScript, Express |
| Persistência local | SQLite |
| Identidade e assinatura | Cognito, AWS KMS |
| Pagamentos | x402 v2, USDC, Base Sepolia |
| Infraestrutura e qualidade | AWS CDK, GitHub Actions, CodeQL, Semgrep |
| Arquitetura AWS alvo (pendente) | AgentCore, DynamoDB, S3, CloudFront e hospedagem das APIs |

## Catálogo de serviços

| Método | Endpoint | Preço por consulta | Finalidade |
|---|---|---:|---|
| GET | `/health` | Gratuito | Saúde da API |
| GET | `/atracoes` | Gratuito | Atrações públicas |
| GET | `/ofertas` | Gratuito | Descoberta de fornecedores |
| GET | `/agenda/cotacoes` | 0,01 USDC | Sessões e preços estimados |
| GET | `/bilheteria/cotacoes` | 0,03 USDC | Preços e vagas simulados |
| GET | `/mobilidade/tempo-de-trajeto` | 0,02 USDC | Estimativas de deslocamento |

## Execução local

### 1. Pré-requisitos

Git, Node.js 24 com npm, Python 3.12, uv, AWS CLI v2 e conta AWS autorizada a utilizar Bedrock, Cognito e KMS. Docker e GitHub CLI são úteis para etapas de infraestrutura e colaboração, mas não são necessários para iniciar os três serviços locais. Os exemplos abaixo utilizam Windows PowerShell.

### 2. Clonar e instalar

```powershell
git clone https://github.com/helenonogueira/smarttrip-agent-x402.git
cd smarttrip-agent-x402
uv python install 3.12
cd buyer
uv sync --locked --all-groups
cd ../seller
npm ci
cd ../frontend
npm ci
cd ../infra
npm ci
cd ..
Copy-Item .env.example .env
Copy-Item frontend/.env.example frontend/.env.local
```

Não sobrescreva arquivos de configuração já existentes.

### 3. Configurar AWS e autenticação

Use um perfil AWS autorizado (substitua `heleno` pelo seu perfil). Para IAM Identity Center:

```powershell
aws configure sso
aws sso login --profile heleno
aws sts get-caller-identity --profile heleno
```

É necessário acesso ao modelo Bedrock configurado pelo projeto na região escolhida. Para pagamentos, utilize uma chave KMS assimétrica `ECC_SECG_P256K1`, `SIGN_VERIFY`, com permissões de leitura da chave pública e assinatura para o serviço local autorizado. O endereço Buyer é derivado da chave pública. A carteira deve possuir USDC de teste; utilize o [Circle Faucet](https://faucet.circle.com/) quando necessário. Configure também o endereço público do Seller. Não utilize fundos de mainnet.

Caso não possua o User Pool e o cliente Cognito, revise e provisione a stack de autenticação manualmente, em uma conta autorizada (pode gerar custos AWS):

```powershell
cd infra
npm run build
npm test -- --runInBand
npm run cdk -- synth
# Somente se o ambiente ainda não estiver preparado:
npm run cdk -- bootstrap --profile heleno
npm run cdk -- diff smarttrip-auth --profile heleno --method template
# Após revisar e aprovar as alterações:
npm run cdk -- deploy smarttrip-auth --profile heleno --require-approval broadening
cd ..
```

Anote os outputs `UserPoolId`, `UserPoolClientId` e `Region`. Crie um usuário convidado pelo console Cognito ou pelo comando abaixo, substituindo os valores:

```powershell
$email = 'usuario@example.com'
aws cognito-idp admin-create-user --user-pool-id '<USER_POOL_ID>' --username $email --user-attributes "Name=email,Value=$email" Name=email_verified,Value=true --desired-delivery-mediums EMAIL --region us-east-1 --profile heleno
```

O usuário recebe uma senha temporária e deve alterá-la no primeiro login. O cadastro público permanece desabilitado.

### 4. Configurar os ambientes

Preencha o `.env` da raiz a partir do template. Principais variáveis:

```dotenv
AWS_REGION=us-east-1
AWS_PROFILE=heleno
BEDROCK_MODEL_ID=<modelo autorizado compatível com o projeto>
COGNITO_USER_POOL_ID=<UserPoolId>
COGNITO_CLIENT_ID=<UserPoolClientId>
FRONTEND_URL=http://localhost:5173
SELLER_BASE_URL=http://localhost:3001
X402_VERSION=2
X402_NETWORK=eip155:84532
X402_FACILITATOR_URL=https://x402.org/facilitator
BUYER_KMS_KEY_ID=<identificador ou alias da chave>
SELLER_WALLET_ADDRESS=<endereço público do seller>
```

Preserve as demais configurações e preços definidos no `.env.example`. Confirme que o Seller carrega a configuração da raiz conforme sua implementação. Não inclua chaves privadas nem credenciais AWS em arquivos.

Em `frontend/.env.local`:

```dotenv
VITE_AWS_REGION=us-east-1
VITE_COGNITO_USER_POOL_ID=<UserPoolId>
VITE_COGNITO_CLIENT_ID=<UserPoolClientId>
VITE_BUYER_API_URL=http://localhost:8000
```

### 5. Iniciar os serviços

Abra três terminais PowerShell, inicialmente na raiz do repositório.

**Terminal 1 — Seller**

```powershell
cd seller
npm run dev
```

**Terminal 2 — Buyer**

```powershell
.\buyer\.venv\Scripts\Activate.ps1
$env:SMARTTRIP_DEVELOPMENT_MODE="1"
$env:SMARTTRIP_AGENT_ENABLED="1"
python -m uvicorn buyer.api.main:create_local_app --factory --host 127.0.0.1 --port 8000
```

**Terminal 3 — Frontend**

```powershell
cd frontend
npm run dev
```

Acesse http://localhost:5173, entre com a conta convidada, escolha o orçamento e envie um pedido. Seller: http://localhost:3001; Buyer: http://127.0.0.1:8000. O modo de desenvolvimento é exclusivamente local, não deve ser exposto à internet.

### 6. Verificações rápidas

```powershell
Invoke-RestMethod http://localhost:3001/health
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod https://x402.org/facilitator/supported
curl.exe -i http://127.0.0.1:8000/tasks
```

Com Cognito configurado, a última requisição deve retornar 401. O facilitador deve anunciar `exact`, versão 2, rede `eip155:84532`. Em caso de pagamento pendente, não repita automaticamente a tarefa: confira o estado e reconcilie a operação.

## Segurança e controle financeiro

O teto padrão é 0,05 USDC; as opções da interface são 0,00, 0,01, 0,03 e 0,05 USDC. O backend usa unidades inteiras (1 USDC = 1.000.000 unidades), reserva antes da assinatura e mantém valores incertos indisponíveis até reconciliação. O modelo não define a identidade, não altera o teto e não recebe a chave privada. Os valores de passeios em BRL são separados dos custos de consultas em USDC.

O Cognito valida a identidade no login; a Buyer API valida assinatura JWT, emissor, expiração, cliente e tipo de token. O acesso às tarefas é vinculado ao `sub` autenticado. O Seller permanece público, mas seus recursos pagos exigem autorização x402 válida.

## Qualidade e testes

Resultados locais da etapa 6:

| Componente | Resultado |
|---|---|
| Buyer | 1.133 testes aprovados; cobertura 92,22% (mínimo 90%) |
| Infraestrutura | 3 testes aprovados; build e synth concluídos |
| Frontend | ESLint e build aprovados; auditoria sem vulnerabilidades |
| Pre-commit | 10/10 hooks aprovados |
| Seller | 109 testes na referência anterior; nova execução pelo CI pendente |

```powershell
cd buyer
uv run --no-sync ruff format --check .
uv run --no-sync ruff check .
uv run --no-sync mypy services api agent tools tests
uv run --no-sync pytest --cov --cov-report=term-missing --cov-report=html -v -ra
uv pip check
uv run --no-sync pip-audit
cd ../seller
npm run format:check
npm run lint
npm run typecheck
npm run build
npm run test:coverage
cd ../frontend
npm run lint
npm run build
cd ../infra
npm run build
npm test -- --runInBand --verbose
npm run cdk -- synth
cd ..
```

O CI inclui validações de repositório, Buyer, Seller, frontend e infraestrutura, além de CodeQL e Semgrep. Os novos jobs ainda precisam executar no GitHub. O CI não faz deploy AWS. Há 18 vulnerabilidades moderadas nas dependências de desenvolvimento da infraestrutura (nenhuma de produção) e um aviso de tamanho do bundle Vite. Os resultados finais de Ruff e Mypy ainda precisam ser confirmados.

## Organização

```text
smarttrip-agent-x402/
├── .github/       # CI e segurança
├── .semgrep/      # Regras de análise
├── buyer/         # API, agente, ferramentas, serviços e testes
├── seller/        # API comercial x402 e testes
├── frontend/      # Dashboard React
├── infra/         # AWS CDK
├── scripts/       # Avaliações e utilitários
├── tests/         # Testes do projeto
├── docs/          # Arquitetura, segurança e evidências
├── AGENTS.md
└── .env.example
```

## Status e próximos passos

- [x] Seller, carteira KMS e controle financeiro.
- [x] Buyer inteligente, avaliação simulada e frontend autenticado.
- [x] Cognito provisionado e integração local executada.
- [x] Liquidações reportadas pelo facilitador na integração local.
- [ ] Consolidar hashes e orçamentos por tarefa, evidências de acesso negado e comparação de fornecedores.
- [ ] Concluir CI/PR da etapa 6 e deploy definitivo (AgentCore, DynamoDB, hospedagem e HTTPS).
- [ ] Consolidar KPI e análise econômica.

O KPI proposto é o percentual de roteiros que atendem preferências, orçamento BRL e horários, comparando uma estratégia inicial e o agente nos mesmos casos simulados. Os custos de consultas devem ser medidos separadamente. A avaliação econômica será teórica, para um endpoint na Base Mainnet em dois volumes mensais, separando receita, custos fixos e variáveis de Buyer e Seller, resultado, custo unitário e preço de equilíbrio. Não há resultados consolidados publicados aqui.

## Documentação e referências

- [Arquitetura](docs/architecture.md) · [Segurança](docs/security.md) · [Instruções para agentes](AGENTS.md)
- [x402](https://docs.x402.org/) · [Base](https://docs.base.org/) · [Circle Faucet](https://faucet.circle.com/)
- [AWS KMS](https://aws.amazon.com/kms/) · [Amazon Bedrock](https://aws.amazon.com/bedrock/) · [Strands Agents](https://strandsagents.com/)
- [Workshop Agentic Payments](https://github.com/gabrielmissio/Workshops-Agentic-Payments-2026-02)

## Autor

**Heleno Nogueira Ferreira Junior** — Fellowship AI/R | Agentic Payments.

[GitHub](https://github.com/helenonogueira)
