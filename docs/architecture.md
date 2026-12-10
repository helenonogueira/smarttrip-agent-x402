
# Arquitetura — SmartTrip Agent

## 1. Visão geral

A arquitetura do SmartTrip Agent separa a interface
do usuário, o agente de inteligência artificial,
a autorização financeira e a comercialização
de informações turísticas.

O objetivo é permitir compras autônomas de informações
sem conceder ao modelo de IA controle sobre a carteira
ou o orçamento autorizado.

Esta documentação descreve a arquitetura proposta.
Os componentes ainda serão implementados e validados.

## 2. Componentes

### Frontend

Tecnologias:

- React.
- TypeScript.
- Vite.
- Amazon Cognito.
- Amazon S3.
- Amazon CloudFront.

Responsabilidades:

- Autenticar usuários.
- Receber pedidos de planejamento de viagens.
- Configurar o orçamento antes da execução.
- Apresentar roteiros recomendados.
- Exibir gastos e saldo disponível.
- Apresentar informações sobre as consultas realizadas.

### Buyer API

Responsabilidades:

- Validar tokens de acesso do Cognito.
- Identificar o usuário autenticado.
- Criar tarefas.
- Registrar o orçamento autorizado.
- Acionar o agente.
- Validar a propriedade das tarefas.
- Retornar resultados ao frontend.

A identidade do usuário será derivada do token
validado, nunca de argumentos fornecidos pelo modelo.

### Agente de inteligência artificial

Tecnologias:

- Python 3.12.
- Strands Agents.
- Amazon Bedrock.
- Amazon Bedrock AgentCore.

Responsabilidades:

- Interpretar pedidos de viagem.
- Consultar informações gratuitas.
- Comparar fornecedores.
- Avaliar a necessidade de informações pagas.
- Solicitar consultas por meio de ferramentas.
- Elaborar roteiros.
- Informar os custos das consultas.

O agente não terá acesso direto ao AWS KMS.

### Serviço de pagamento

Responsabilidades:

- Interpretar os requisitos de pagamento x402.
- Validar rede, ativo, destinatário e valor.
- Verificar a política de fornecedores autorizados.
- Verificar o orçamento da tarefa.
- Reservar valores atomicamente.
- Solicitar assinatura ao AWS KMS.
- Executar a requisição autenticada pelo pagamento.
- Registrar resultados e evidências.
- Reconciliar pagamentos com resultado incerto.

### Seller API

Tecnologias:

- Node.js 24.
- TypeScript.
- Express.
- x402 v2.

Responsabilidades:

- Publicar metadados gratuitos das ofertas.
- Disponibilizar informações públicas.
- Retornar HTTP 402 para recursos pagos.
- Verificar autorizações de pagamento.
- Coordenar a liquidação com o facilitador.
- Entregar o recurso após pagamento válido.

### AWS KMS

Responsável pela custódia da chave de assinatura.

Configuração proposta:

- Key spec: ECC_SECG_P256K1.
- Key usage: SIGN_VERIFY.

A permissão kms:Sign será limitada à role
dedicada ao serviço de pagamento.

### Amazon DynamoDB

Responsável pela persistência de tarefas,
orçamentos, reservas e pagamentos.

### Facilitador x402

Responsável pela verificação e liquidação dos
pagamentos na Base Sepolia.

O facilitador será externo à infraestrutura AWS.

A escolha definitiva dependerá da compatibilidade
com x402 v2 e a rede de testes.

## 3. Diagrama de arquitetura

```mermaid
flowchart TD
    U[Usuario] --> F[Frontend React]
    F --> C[Amazon Cognito]
    C --> F
    F --> API[Buyer API autenticada]
    API --> A[Strands Agent - AgentCore]
    A --> B[Amazon Bedrock]
    A -->|Consulta gratuita| S[Seller API x402]
    A -->|Solicita compra| P[Servico de pagamento]
    P --> D[Amazon DynamoDB]
    P --> K[AWS KMS]
    P -->|Requisicao x402| S
    S --> X[Facilitador x402]
    X --> BC[Base Sepolia]
    S -->|Dados adquiridos| P
    P --> A
    A --> API
    API --> F
```

## 4. Fluxo de pagamento

```mermaid
sequenceDiagram
    participant A as Agente
    participant P as Servico de pagamento
    participant D as DynamoDB
    participant K as AWS KMS
    participant S as Seller
    participant X as Facilitador
    participant B as Base Sepolia

    A->>P: Solicitar consulta paga
    P->>S: Consultar recurso
    S-->>P: HTTP 402 e PAYMENT-REQUIRED
    P->>P: Validar requisitos
    P->>D: Reservar valor atomicamente

    alt Orcamento autorizado
        D-->>P: Reserva confirmada
        P->>K: Solicitar assinatura
        K-->>P: Assinatura
        P->>S: Requisicao com PAYMENT-SIGNATURE
        S->>X: Verificar e liquidar
        X->>B: Submeter transacao
        B-->>X: Resultado da liquidacao
        X-->>S: Pagamento confirmado
        S-->>P: Recurso e PAYMENT-RESPONSE
        P->>D: Confirmar gasto
        P-->>A: Informacao adquirida
    else Orcamento insuficiente
        D-->>P: Reserva rejeitada
        P-->>A: Compra bloqueada antes da assinatura
    end
```

## 5. Controle financeiro

Os valores financeiros serão representados em
unidades inteiras de USDC.

O USDC possui seis casas decimais.

| Valor em USDC | Unidades inteiras |
|---|---|
| 0,01 | 10000 |
| 0,02 | 20000 |
| 0,03 | 30000 |
| 0,05 | 50000 |

O saldo disponível será calculado como:

    saldo = teto - gastos_confirmados - reservas_pendentes

A reserva deverá ocorrer atomicamente antes da assinatura.

Uma operação com resultado incerto deverá permanecer
reservada até que seja possível reconciliar seu estado.

## 6. Modelagem inicial de dados

### Tabela smarttrip-tasks

Campos propostos:

- task_id
- user_id
- status
- budget_units
- spent_units
- reserved_units
- created_at
- updated_at

### Tabela smarttrip-payments

Campos propostos:

- payment_id
- task_id
- provider
- resource
- amount_units
- network
- asset
- recipient
- status
- transaction_hash
- created_at
- updated_at

Os campos e índices serão refinados durante
a implementação do controle financeiro.

## 7. Estratégia de decisão

O agente deverá consultar primeiro os dados gratuitos.

A agenda será priorizada quando o usuário possuir
flexibilidade de datas e horários.

A bilheteria será priorizada quando o pedido depender
de disponibilidade atual de vagas.

A mobilidade será consultada quando o deslocamento
puder alterar a viabilidade do roteiro.

Caso o orçamento seja insuficiente, o agente deverá
informar quais dados não puderam ser confirmados.

## 8. Infraestrutura AWS

Serviços planejados:

- Amazon Cognito.
- Amazon Bedrock.
- Amazon Bedrock AgentCore.
- Amazon DynamoDB.
- AWS KMS.
- AWS Lambda.
- Amazon API Gateway.
- Amazon S3.
- Amazon CloudFront.
- Amazon CloudWatch.
- Amazon ECR, se necessário.

A infraestrutura será definida utilizando AWS CDK.

A implantação definitiva dos componentes será
validada conforme a compatibilidade das bibliotecas.

## 9. Deploy

Todos os deploys serão realizados manualmente.

Os workflows do GitHub serão responsáveis somente
por validação, testes, build e análise de segurança.

## 10. Decisões de arquitetura

- Separar decisão do agente e autorização financeira.
- Utilizar um único seller com três rotas pagas.
- Utilizar AWS KMS para custódia da chave.
- Utilizar DynamoDB para controle financeiro.
- Utilizar dados turísticos fictícios.
- Utilizar exclusivamente Base Sepolia na demonstração.
- Evitar arquiteturas multiagentes desnecessárias.
- Validar a primeira compra x402 antes de integrar o LLM.

## 11. Pontos pendentes de validação

- Compatibilidade entre o SDK x402 e o assinador KMS.
- Facilitador utilizado na Base Sepolia.
- Modelo Bedrock disponível na conta AWS.
- Estratégia de hospedagem do seller.
- Integração entre Buyer API e AgentCore.
- Idempotência e reconciliação de pagamentos.
- Custos efetivos da infraestrutura.
