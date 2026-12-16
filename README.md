# ✈️ SmartTrip Agent

**Planeje viagens com inteligência artificial. Pague somente pelas informações necessárias, dentro do limite que você autoriza.**

![Python](https://img.shields.io/badge/Python-3.12-blue) ![Node](https://img.shields.io/badge/Node.js-24-green) ![React](https://img.shields.io/badge/React-TypeScript-blue) ![x402](https://img.shields.io/badge/x402-v2-purple) ![Network](https://img.shields.io/badge/Base-Sepolia-blue) ![Tests](https://img.shields.io/badge/Tests-1421%20passed-brightgreen) ![Coverage](https://img.shields.io/badge/Buyer%20coverage-91.12%25-brightgreen)

Projeto individual da Fellowship AI/R — Agentic Payments, trilha de Viagens.

[Experimente localmente](#execução-local) · [Cenários](#cenários-de-utilização) · [Arquitetura](docs/architecture.md) · [Segurança](docs/security.md)

## Por que SmartTrip?

<img width="1892" height="894" alt="tela agente de viagens" src="https://github.com/user-attachments/assets/8f8da33c-c27b-4dce-8f22-1fb67195f763" />


Um roteiro pode parecer perfeito até que uma sessão esteja indisponvel ou o deslocamento torne impossvel chegar a tempo. Consultar todas as fontes também tem custo. O SmartTrip combina planejamento com IA e aquisição seletiva de informações por micropagamentos: o agente decide **o que consultar**, enquanto o backend decide **se pode pagar**.

O Seller comercializa informações tursticas; o Buyer utiliza Strands Agents e Amazon Bedrock para avaliar ofertas e elaborar recomendações. O usuário autoriza previamente um teto de gastos e acompanha o consumo no dashboard autenticado.

> Demonstração funcional local com serviços AWS integrados e backend provisionado na AWS. A execução financeira completa na nuvem ainda não foi comprovada. Dados tursticos fictcios; pagamentos em USDC de teste na Base Sepolia, sem valor monetário real. Não há reserva ou compra real de ingressos.

## Cenários de utilização

### 1. Explore Salvador sem pagar por consultas

**Pedido:** Planeje um dia no Pelourinho e no Mercado Modelo para quatro pessoas, priorizando atrações gratuitas.

**Limite:** 0,00 USDC.

**Resultado observado:** tarefa concluda, roteiro apresentado, consumo e reservas pendentes iguais a zero.

<img width="792" height="731" alt="- 34-07-smarttrip-free-recommendation png" src="https://github.com/user-attachments/assets/542cd53a-153d-442a-a500-2625214611d5" />




### 2. Quando informação adicional faz diferença

**Pedido:** Planeje um passeio de barco em Salvador para quatro pessoas em 20/12/2026, saindo do Mercado Modelo  s 14h, de carro, com R$ 400 para ingressos. Considere horários, disponibilidade e deslocamento.

**Limite:** 0,05 USDC.

O agente pode consultar bilheteria (0,03 USDC) e mobilidade (0,02 USDC), ou selecionar outras ofertas conforme a necessidade. Na avaliação com Bedrock real e pagamentos simulados, a consulta de mobilidade permitiu descartar a sessão das 14h30 e recomendar a das 16h, por R$ 360 para quatro pessoas. Na integração local, o facilitador reportou liquidações bem-sucedidas de agenda e mobilidade; a associação dos hashes a cada tarefa ainda precisa ser conferida.

<img width="880" height="838" alt="34-14-smarttrip-paid-recommendation" src="https://github.com/user-attachments/assets/afeac6e9-09a9-47b5-92ab-8c620b3a7699" />

### 3. O agente não pode gastar além do autorizado

Repita o pedido anterior com limite de 0,03 USDC. Se a bilheteria consumir todo o limite, a consulta de mobilidade deve ser bloqueada antes da assinatura. Outra combinação possvel é agenda + mobilidade. A escolha é dinâmica; o teto é determinstico.

A avaliação simulada confirmou o respeito ao limite. Os logs da integração local também registraram requisições HTTP 402 sem assinatura posterior no trecho apresentado, mas não comprovam isoladamente o motivo do bloqueio nem o consumo por tarefa.

A evidência visual local `34-19-smarttrip-limited-recommendation` mostra a combinação agenda + mobilidade (0,03 USDC informados pelo agente), sem comprovar isoladamente o bloqueio antes da assinatura.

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
| Infraestrutura AWS (CDK) | AgentCore, DynamoDB, Lambda; S3/CloudFront definidos, hospedagem frontend bloqueada por SCP |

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
BEDROCK_MODEL_ID=<modelo autorizado compatvel com o projeto>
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

Acesse http://localhost:5173, entre com a conta convidada, escolha o orçamento e envie um pedido. Seller: http://localhost:3001; Buyer: http://127.0.0.1:8000. O modo de desenvolvimento é exclusivamente local, não deve ser exposto   internet.

### 6. Verificações rápidas

```powershell
Invoke-RestMethod http://localhost:3001/health
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod https://x402.org/facilitator/supported
curl.exe -i http://127.0.0.1:8000/tasks
```

Com Cognito configurado, a última requisição deve retornar 401. O facilitador deve anunciar `exact`, versão 2, rede `eip155:84532`. Em caso de pagamento pendente, não repita automaticamente a tarefa: confira o estado e reconcilie a operação.

## Segurança e controle financeiro

O teto padrão é 0,05 USDC; as opções da interface são 0,00, 0,01, 0,03 e 0,05 USDC. O backend usa unidades inteiras (1 USDC = 1.000.000 unidades), reserva antes da assinatura e mantém valores incertos indisponveis até reconciliação. O modelo não define a identidade, não altera o teto e não recebe a chave privada. Os valores de passeios em BRL são separados dos custos de consultas em USDC.

O Cognito valida a identidade no login; a Buyer API valida assinatura JWT, emissor, expiração, cliente e tipo de token. O acesso  s tarefas é vinculado ao `sub` autenticado. O Seller permanece público, mas seus recursos pagos exigem autorização x402 válida.

## Qualidade e testes

Resultados das validações finais (etapa 7 e correção HTTPS):

| Componente | Resultado |
|---|---|
| Buyer | 1.269 testes aprovados; cobertura 91,12% (mnimo 90%) |
| Infraestrutura | 3 testes aprovados; build e synth concludos |
| Frontend | ESLint e build aprovados; auditoria sem vulnerabilidades |
| Pre-commit | 10/10 hooks aprovados |
| Seller | 112 testes aprovados; cobertura de linhas 99,09% |

```powershell
cd buyer
uv run --no-sync ruff format --check .
uv run --no-sync ruff check .
uv run --no-sync mypy --config-file pyproject.toml services api tests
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

O CI inclui validações de repositório, Buyer, Seller, frontend e infraestrutura, além de CodeQL e Semgrep. CI, CodeQL e Semgrep aprovados na main após o PR #19. Total: 1.421 testes (Buyer, Seller e CDK). O CI não faz deploy AWS. Há 18 vulnerabilidades moderadas nas dependências de desenvolvimento da infraestrutura (nenhuma de produção) e um aviso de tamanho do bundle Vite. Ruff e Mypy aprovados na validação final.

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

## Backend AWS e implantação manual

Seis stacks foram implantadas em `us-east-1`: autenticação, armazenamento, Seller, serviço de pagamentos, AgentCore e Buyer. A stack de frontend não foi concluída devido à negativa explícita de `cloudfront:CreateOriginAccessControl` pela SCP da conta. O frontend permanece local.

```mermaid
flowchart TD
    F[React local] <-->|Login SRP| C[Cognito]
    F -->|JWT HTTPS| B[Buyer Lambda]
    B --> A[AgentCore Runtime / Strands]
    A --> M[Bedrock Claude Haiku 4.5]
    A --> P[Payment Lambda]
    B --> D[(DynamoDB)]
    A --> D
    P --> D
    P --> K[KMS assinatura]
    P -->|x402 HTTPS| S[Seller Lambda]
    S --> X[Facilitador x402]
    X --> N[Base Sepolia]
```

### Implantação em conta autorizada

Prepare Docker, AWS CLI, CDK bootstrap, chave KMS existente e carteiras de teste conforme a seção local. Execute a partir de `infra`, revise `cdk synth` e `cdk diff` antes de cada deploy. Substitua os placeholders pelos outputs das stacks anteriores e pelos identificadores da sua conta. Não utilize fundos reais.

```powershell
$env:BUILDX_NO_DEFAULT_ATTESTATIONS="1"
npx cdk deploy smarttrip-auth --profile heleno --exclusively --require-approval broadening
npx cdk deploy smarttrip-storage --profile heleno --exclusively --require-approval broadening
npx cdk deploy smarttrip-seller --profile heleno --exclusively --require-approval broadening --parameters "SellerWalletAddress=<SELLER_ADDRESS>" --parameters "FrontendUrl=http://localhost:5173"
npx cdk deploy smarttrip-payment --profile heleno --exclusively --require-approval broadening --parameters "WalletKeyArn=<KMS_KEY_ARN>" --parameters "SellerBaseUrl=<SELLER_HTTPS_URL>" --parameters "SellerWalletAddress=<SELLER_ADDRESS>"
npx cdk deploy smarttrip-agentcore --profile heleno --exclusively --require-approval broadening --parameters "SellerBaseUrl=<SELLER_HTTPS_URL>"
npx cdk deploy smarttrip-buyer --profile heleno --exclusively --require-approval broadening --parameters "CognitoUserPoolId=<POOL_ID>" --parameters "CognitoClientId=<CLIENT_ID>" --parameters "FrontendUrl=http://localhost:5173"
```

Confira os nomes das stacks e parâmetros com `npx cdk list` e `npx cdk synth` antes de executar; os exemplos não substituem a revisão da configuração da conta. O CI não provisiona recursos AWS. Não implante a stack de frontend enquanto a restrição SCP permanecer.

### Acesso ao backend sem serviços locais

Configure `frontend/.env.local` com `VITE_BUYER_API_URL=<BuyerApiUrl HTTPS>`, `VITE_COGNITO_USER_POOL_ID` e `VITE_COGNITO_CLIENT_ID` dos outputs. Reinicie o Vite e confirme no Network que as chamadas usam HTTPS da AWS, não localhost:8000. Mantenha Buyer e Seller locais desligados. O login é restrito a usuários convidados. A integração frontend/API na nuvem apresentou falha de configuração durante a validação final.

```powershell
$BuyerApiUrl = '<BuyerApiUrl>'
$SellerApiUrl = '<SellerApiUrl>'
curl.exe -i "$BuyerApiUrl/health"
curl.exe -i "$SellerApiUrl/ofertas"
curl.exe -i -X POST "$BuyerApiUrl/tasks" -H "Content-Type: application/json" --data-raw '{\"prompt\":\"Planeje uma viagem cultural em Salvador.\",\"budget_limit_units\":50000}'
curl.exe -i "$SellerApiUrl/agenda/cotacoes?attractionId=passeio-de-barco&startDate=2026-12-20&endDate=2026-12-20"
curl.exe -i "$SellerApiUrl/bilheteria/cotacoes?attractionId=passeio-de-barco&date=2026-12-20&groupSize=4"
curl.exe -i "$SellerApiUrl/mobilidade/tempo-de-trajeto?originId=mercado-modelo&destinationId=passeio-de-barco&departureTime=14%3A00&transportMode=car"
```

Resultados observados na AWS: Buyer health 200, catálogo Seller 200, POST sem token 401 e tabela operacional vazia na consulta posterior; três recursos pagos retornaram 402, rede `eip155:84532`, valores 10000/30000/20000 e URL HTTPS exatamente correspondente à solicitação após PR #19.

Para uso autenticado, a API recebe `Authorization: Bearer <access token Cognito válido>`. Crie a tarefa com `POST /tasks` (JSON UTF-8 com `prompt` e `budget_limit_units`), execute com `POST /tasks/{task_id}/execute` e consulte `GET /tasks/{task_id}` e `GET /tasks/{task_id}/payments`. Não registre tokens nem repita automaticamente uma execução incerta. A execução autenticada completa com liquidação na AWS não foi confirmada.

## Protocolo x402 e fluxo financeiro

1. Buyer descobre ofertas gratuitas e solicita o recurso pago.
2. Seller responde HTTP 402 com `PAYMENT-REQUIRED`.
3. Buyer valida rede, ativo, destinatário, valor, URL e orçamento; reserva atomicamente antes de assinar.
4. Serviço de pagamento utiliza KMS para assinar a autorização EIP-3009 e envia `PAYMENT-SIGNATURE`.
5. Seller utiliza o facilitador para verificar e liquidar; o Buyer valida `PAYMENT-RESPONSE` e registra o resultado antes de liberar a operação.

O controle financeiro usa estados persistidos, reservas, identificadores únicos e bloqueio conservador em situações incertas. A chave privada não é exportada ao agente. O serviço de pagamentos tem permissão de assinatura sobre a chave específica; o modelo não possui essa permissão. A prevenção de repetição não equivale a garantia absoluta de disponibilidade ou liquidação.

## KPI de negócio

**Taxa de recomendações turísticas viáveis (TRTV)** = recomendações que atendem simultaneamente preferências, orçamento BRL, horários/deslocamento e disponibilidade / total de recomendações × 100.

No cenário local de passeio de barco, a chegada estimada às 14h45 torna a sessão das 14h30 inviável; a alternativa das 16h oferece 75 minutos de margem. Isso demonstra qualitativamente a contribuição dos dados de mobilidade. Os valores turísticos são simulados. O teste comparativo da mesma amostra com e sem dados pagos ainda não foi realizado; não há percentual de melhoria medido. Indicadores secundários: respeito ao teto, custo de aquisição por recomendação e resolução gratuita.

## Viabilidade econômica — projeção Seller

Referência: bilheteria a US$ 0,03 por consulta, eventual operação comercial com USDC equivalente a US$ 1. Premissas ilustrativas, sem Free Tier: Lambda x86 512 MB, 2 segundos acumulados e duas requisições por compra; logs 10 KB; reserva variável adicional US$ 0,001 por compra e custo fixo US$ 50/mês. Tarifas de referência: Lambda US$ 0,0000166667/GB-s e US$ 0,20/milhão de requisições; CloudWatch US$ 0,50/GB ingerido. Confirmar tarifas vigentes antes de uso comercial.

Custo variável unitário estimado: US$ 0,00102207. Margem de contribuição: US$ 0,02897793.

| Indicador | 10 mil compras/mês | 100 mil compras/mês |
|---|---:|---:|
| Receita | US$ 300,00 | US$ 3.000,00 |
| Custo variável | US$ 10,22 | US$ 102,21 |
| Custo fixo | US$ 50,00 | US$ 50,00 |
| Resultado operacional | US$ 239,78 | US$ 2.847,79 |
| Margem | 79,93% | 94,93% |
| Preço mínimo de equilíbrio | US$ 0,006022 | US$ 0,001522 |

Ponto de equilíbrio: arredondar para cima 50 / (0,03 − 0,00102207) = **1.726 consultas/mês**. Uma tarifa ilustrativa de cartão de 2,9% + US$ 0,30 custaria US$ 0,30087 por venda de US$ 0,03. x402 evita essa estrutura tarifária específica, mas não elimina custos de rede ou facilitação.

O Buyer possui custos próprios de Bedrock, AgentCore, Lambda, KMS, DynamoDB, Cognito e aquisição de dados (teto de USDC 0,05 por tarefa). Não há receita Buyer definida nem medição completa desses custos. Portanto, a projeção não demonstra lucratividade do sistema completo. Custos de dados reais, tributos, aquisição de clientes e liquidação em produção não foram medidos. Não houve faturamento real na testnet.

## Fluxo de colaboração e status final

Alterações em branches dedicadas, PR para main, validações obrigatórias e squash merge. A main possui proteção contra alterações diretas e checks obrigatórios. Deploy manual após aprovação; CI não é CD.

- [x] Backend AWS provisionado, HTTPS e três rotas 402 validadas.
- [x] HTTP 401 sem token e tabela operacional vazia observados.
- [x] Três cenários locais documentados, testes e análise de segurança aprovados.
- [x] KPI definido e projeção econômica Seller documentada.
- [ ] Execução financeira completa autenticada na AWS, hashes correlacionados por tarefa e confirmação independente na blockchain.
- [ ] Evidência de bloqueio antes da assinatura por tarefa e cenário gratuito com teto positivo e fundos disponíveis.
- [ ] Benchmark comparativo do KPI e custos completos do Buyer.
- [ ] Hospedagem frontend CloudFront (restrição SCP).

O facilitador externo apresentou falhas transitórias durante os testes AWS. Os resultados locais, as validações AWS e as projeções são evidências distintas. Não há reserva real de ingressos nem dados turísticos de produção.

## Documentação e referências

- [Arquitetura](docs/architecture.md) · [Segurança](docs/security.md) · [Instruções para agentes](AGENTS.md)
- [x402](https://docs.x402.org/) · [Base](https://docs.base.org/) · [Circle Faucet](https://faucet.circle.com/)
- [AWS KMS](https://aws.amazon.com/kms/) · [Amazon Bedrock](https://aws.amazon.com/bedrock/) · [Strands Agents](https://strandsagents.com/)
- [Workshop Agentic Payments](https://github.com/gabrielmissio/Workshops-Agentic-Payments-2026-02)

- [Lambda Pricing](https://aws.amazon.com/lambda/pricing/) · [CloudWatch Pricing](https://aws.amazon.com/cloudwatch/pricing/) · [DynamoDB Pricing](https://aws.amazon.com/dynamodb/pricing/)
- [Bedrock Pricing](https://aws.amazon.com/bedrock/pricing/) · [AgentCore Pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) · [KMS Pricing](https://aws.amazon.com/kms/pricing/)

## Autor

**Heleno Nogueira Ferreira Junior** — Fellowship AI/R | Agentic Payments.

[GitHub](https://github.com/helenonogueira)
