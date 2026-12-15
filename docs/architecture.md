# Arquitetura — SmartTrip Agent

## 1. Visão geral e status

A arquitetura separa interface, decisão do agente, autorização financeira e comercialização de informações. A integração funcional atual utiliza frontend React, Buyer FastAPI, Strands Agents, Bedrock, Seller Express, Cognito, KMS, SQLite local e facilitador x402 externo. AgentCore, DynamoDB e hospedagem definitiva são arquitetura alvo, não recursos comprovadamente implantados.

## 2. Componentes

| Componente | Responsabilidade | Estado |
|---|---|---|
| Frontend React/TypeScript/Vite | Login Amplify, pedido, teto prévio, roteiro Markdown, saldo e histórico | Local funcional |
| Cognito | User Pool por convite, cliente público SRP | Provisionado |
| Buyer API FastAPI | JWT, identidade pelo sub, propriedade, criação e execução de tarefas | Local funcional |
| Strands/Bedrock | Interpretar pedido, descobrir ofertas, escolher ferramentas e recomendar | Integrado |
| Serviço de pagamento | Validar requisitos, reservar, assinar, registrar e reconciliar | Implementado localmente |
| SQLite | Persistência operacional de tarefas, reservas e pagamentos | Local |
| Seller Node/Express | Catálogo gratuito, HTTP 402, verificação e liquidação, entrega | Local funcional |
| KMS | Custódia ECC_SECG_P256K1, SIGN_VERIFY | Integrado |
| Facilitador | Verificar e liquidar x402 v2 exact em Base Sepolia | Compatibilidade e sucesso reportados |
| AgentCore/DynamoDB/S3/CloudFront | Runtime, persistência e hospedagem definitiva | Pendentes |

## 3. Arquitetura local

```mermaid
flowchart TD
    U[Usuário] --> F[Frontend React]
    F <-->|SRP| C[Cognito]
    F -->|Bearer access token| API[Buyer API]
    API --> A[Strands Agent]
    A --> B[Bedrock]
    A --> P[Serviço de pagamento]
    API --> D[(SQLite)]
    P --> D
    P --> K[KMS]
    P --> S[Seller x402]
    S --> X[Facilitador]
    X --> BC[Base Sepolia]
    S --> P
    P --> A
    A --> API
    API --> F
```

O runner local instancia os componentes de pagamento e o cliente KMS no mesmo processo. O modelo recebe ferramentas restritas, não credenciais ou uma ferramenta genérica de assinatura. Isso não equivale à separação IAM exigida para produção.

## 4. Fluxo autenticado e financeiro

O frontend obtém access token Cognito e o envia à Buyer API. A API valida o token e deriva a identidade de `sub`, cria tarefa com orçamento definido fora do chat e executa o agente. O frontend apresenta os valores retornados pelo backend, não valores calculados pelo LLM.

```mermaid
sequenceDiagram
    participant A as Agente
    participant P as Serviço de pagamento
    participant D as Repositório local
    participant K as KMS
    participant S as Seller
    participant X as Facilitador
    participant B as Base Sepolia
    A->>P: Solicitar consulta
    P->>S: GET recurso
    S-->>P: HTTP 402 e PAYMENT-REQUIRED
    P->>P: Validar requisitos e política
    P->>D: Reservar valor atomicamente
    alt Saldo suficiente
        D-->>P: Reserva confirmada
        P->>K: Assinar autorização
        K-->>P: Assinatura
        P->>S: PAYMENT-SIGNATURE
        S->>X: Verificar e liquidar
        X->>B: Submeter transação
        B-->>X: Resultado
        X-->>S: Resultado da liquidação
        S-->>P: Recurso e PAYMENT-RESPONSE
        P->>P: Validar recibo
        P->>D: Confirmar gasto válido
        P-->>A: Dados adquiridos
    else Saldo insuficiente
        D-->>P: Reserva rejeitada
        P-->>A: Bloqueio antes da assinatura
    end
```

Em caso de resultado incerto, a reserva permanece indisponível até reconciliação. O fluxo acima descreve o caminho de sucesso e o bloqueio por orçamento; não representa todos os caminhos de erro.

## 5. Controle financeiro

| USDC | Unidades inteiras |
|---|---:|
| 0,01 | 10000 |
| 0,02 | 20000 |
| 0,03 | 30000 |
| 0,05 | 50000 |

`saldo = teto - gastos_confirmados - reservas_pendentes`

O teto máximo e padrão é 50000 unidades. Zero desativa compras. Reservas atômicas precedem assinaturas; idempotência e reconciliação são implementadas no repositório local. O modelo não pode modificar o orçamento.

## 6. Persistência e API

A persistência atual é SQLite. A API expõe `POST /tasks`, `GET /tasks`, `GET /tasks/{task_id}`, `POST /tasks/{task_id}/execute` e `GET /tasks/{task_id}/payments`, com identidade vinculada ao usuário autenticado. A resposta de tarefa inclui identificador, prompt, status, orçamento, valores confirmados, pendentes e disponíveis, e timestamps. A resposta de pagamento inclui identificador, serviço, valor, status, rede, hash quando disponível e timestamps.

A modelagem alvo em DynamoDB preserva as entidades `smarttrip-tasks` (identidade, estado, orçamento e timestamps) e `smarttrip-payments` (tarefa, fornecedor, recurso, valor, rede, ativo, destinatário, estado, hash e timestamps). Campos físicos e índices devem ser definidos no deploy; operações condicionais/transacionais devem preservar as garantias locais de concorrência e idempotência.

## 7. Estratégia de decisão

O agente consulta informações gratuitas primeiro e descobre ofertas antes de consultar serviços pagos. Agenda é indicada para flexibilidade de datas; bilheteria para disponibilidade de vagas; mobilidade quando deslocamento altera a viabilidade. O agente deve explicitar dados não confirmados. O dashboard é a fonte de verdade dos custos USDC. Dados turísticos são fictícios; recomendações não representam reservas reais.

## 8. Arquitetura AWS alvo

```mermaid
flowchart TD
    U[Usuário] --> F[S3 + CloudFront]
    F <--> C[Cognito]
    F --> API[Buyer API HTTPS]
    API --> A[AgentCore Runtime]
    A --> B[Bedrock]
    A --> P[Serviço de pagamento com role dedicada]
    P --> D[(DynamoDB)]
    P --> K[KMS]
    P --> S[Seller API HTTPS]
    S --> X[Facilitador externo]
    X --> N[Base Sepolia]
```

A role do AgentCore não deve ter `kms:Sign`. A role dedicada ao pagamento deve ser limitada à chave autorizada. Lambda, API Gateway, ECR e CloudWatch são opções previstas para a implantação, cuja composição definitiva depende de validação. O deploy é manual via CDK; GitHub Actions apenas valida código, testes, build e segurança.

## 9. Decisões e pendências

- Um único agente e Seller com três rotas pagas, evitando complexidade multiagente desnecessária.
- Dados turísticos simulados e rede de teste exclusivamente.
- KMS, facilitador e Bedrock integrados localmente; Cognito provisionado.
- Confirmar hashes e orçamentos por tarefa, consolidar evidências e KPI.
- Migrar persistência para DynamoDB e validar concorrência no ambiente AWS.
- Implantar AgentCore, isolamento IAM de assinatura, APIs HTTPS, frontend e observabilidade.
- Consolidar custos efetivos e análise econômica teórica.
