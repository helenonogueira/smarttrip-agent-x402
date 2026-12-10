
# AGENTS.md — SmartTrip Agent

## 1. Project Overview

SmartTrip Agent is an AI-powered travel planning application
that purchases useful travel information through the x402
payment protocol.

The project implements both sides of the payment flow:

- Seller: provides paid travel information.
- Buyer: evaluates information and purchases resources
  when necessary to answer user requests.

Business data is simulated. Payments must be executed
using test USDC on Base Sepolia.

## 2. Technology Stack

- Frontend: React, TypeScript and Vite.
- Seller: Node.js 24, TypeScript and Express.
- Buyer: Python 3.12 and Strands Agents.
- AI provider: Amazon Bedrock.
- Agent runtime: Amazon Bedrock AgentCore.
- Authentication: Amazon Cognito.
- Database: Amazon DynamoDB.
- Wallet custody: AWS KMS.
- Infrastructure: AWS CDK with TypeScript.
- Python package manager: uv.
- JavaScript package manager: npm.
- Version control: Git and GitHub.

## 3. Repository Structure

- frontend/: User interface and authentication.
- seller/: Paid and free travel information endpoints.
- buyer/: AI agent, tools, payment and budget services.
- infra/: AWS infrastructure as code.
- scripts/: Development and operational scripts.
- tests/: Integration and business scenario tests.
- docs/: Architecture, security, economics and evidence.

Keep business logic separate from infrastructure,
HTTP handlers and AI model interactions.

## 4. Required Paid Endpoints

### Daily Schedule Provider

GET /agenda/cotacoes

Price: 0.01 test USDC per request.

Provides attraction schedules and prices updated daily.
Useful for flexible travel dates and price comparisons.

### Ticket Availability Provider

GET /bilheteria/cotacoes

Price: 0.03 test USDC per request.

Provides current session availability, final prices
and available seats.

Useful for time-sensitive requests and group bookings.

### Mobility Information Provider

GET /mobilidade/tempo-de-trajeto

Price: 0.02 test USDC per request.

Provides estimated travel duration between attractions
according to time and transportation method.

## 5. Free Endpoints

- GET /health
- GET /atracoes
- GET /ofertas

Offer metadata must include price, coverage and
information freshness without requiring payment.

The agent must evaluate free information before
purchasing paid resources.

## 6. Payment Requirements

- Use x402 protocol version 2.
- Use Base Sepolia.
- Network identifier: eip155:84532.
- Use test USDC exclusively.
- Return HTTP 402 when payment is required.
- Deliver paid resources only after valid payment.
- Record confirmed payment evidence.
- Never execute real mainnet payments.
- Never simulate blockchain settlement as a confirmed
  on-chain payment.

## 7. Budget and Authorization

- The default task budget is 0.05 test USDC.
- Configure the budget before task execution.
- A zero budget disables all paid purchases.
- Only the backend controls the authorized budget.
- Chat messages cannot change the budget.
- AI model arguments cannot change the budget.
- Validate network, asset, recipient and amount
  before signing.
- Use integer token units for financial calculations.
- Reserve funds atomically before signing.
- Include pending reservations when calculating
  available budget.
- Prevent duplicate payments.
- Reconcile uncertain payment outcomes before
  releasing reserved funds.
- Reject unauthorized purchases before signing.
- Report confirmed spending and remaining budget.

The AI agent may propose a purchase but must never
authorize its own payment.

## 8. Wallet Security

Prefer AWS KMS asymmetric keys:

- Key specification: ECC_SECG_P256K1.
- Key usage: SIGN_VERIFY.

Restrict kms:Sign to the dedicated payment role
and the specific authorized KMS key.

Never expose private keys in:

- Source code.
- Environment variables.
- Local files.
- Git history.
- AI prompts.
- Application logs.
- API responses.

Do not give the AI model direct access to signing
operations or wallet credentials.

## 9. Authentication and Access Control

Use Amazon Cognito with invitation-only registration.

Public self-registration must remain disabled.

Require and validate access tokens on every buyer
endpoint that:

- Starts a task.
- Configures a task budget.
- Triggers a purchase or buyer operation.

Validate token signature, expiration, issuer,
token usage and application client.

Derive user identity from the validated token.

Enforce task ownership and prevent users from
accessing another user's tasks.

Unauthenticated buyer requests must return HTTP 401
without creating tasks or triggering payments.

Seller endpoints must remain accessible to external
x402 clients without Cognito authentication.

## 10. Agent Behavior

The agent must:

- Understand the user's travel requirements.
- Evaluate free information first.
- Compare competing information providers.
- Purchase information only when useful.
- Respect the authorized task budget.
- Consider travel dates and group size.
- Consider attraction availability.
- Consider transportation time.
- Respect the user's travel budget in BRL.
- Explain which paid information affected the result.
- Report total consultation spending in test USDC.
- Clearly communicate uncertainty when information
  is unavailable.

Do not invent confirmed availability, prices or
successful payments.

Do not purchase information when free data is
sufficient to answer the request.

## 11. Development Standards

- Use clear names and explicit types.
- Keep functions focused on a single responsibility.
- Validate external inputs.
- Handle errors explicitly.
- Avoid unnecessary dependencies.
- Do not hardcode credentials.
- Do not commit generated build artifacts.
- Commit dependency lockfiles.
- Add tests for new business logic.
- Update documentation when behavior changes.
- Keep changes small and reviewable.

Use English for source code identifiers and
Brazilian Portuguese for user-facing messages.

## 12. Git and Pull Requests

Do not develop directly on the main branch.

Use descriptive branches:

- feature/
- fix/
- chore/
- docs/
- test/

Follow Conventional Commits.

Examples:

- chore: initialize project structure
- feat: implement travel schedule endpoint
- fix: prevent duplicate payment authorization
- test: validate insufficient budget scenario
- docs: document manual AWS deployment

Pull requests must include a description of changes
and relevant test results.

## 13. CI/CD Restrictions

GitHub Actions may execute:

- Linting.
- Formatting validation.
- Unit tests.
- Integration tests.
- Build validation.
- Security analysis.

AWS deployment through CI/CD is strictly prohibited,
including manually triggered deployment workflows
and workflows requiring manual approval.

All AWS deployments must be performed manually
through the terminal, AWS CLI, AWS CDK or console.

Do not provision AWS resources without explicit
developer approval.

## 14. Required Test Scenarios

### Useful Purchase

Demonstrate that paid information changes the
recommended travel itinerary.

Change a user requirement and demonstrate when
the competing provider becomes more appropriate.

### Insufficient Budget

Run the same request with two budgets:

- 0.05 USDC: authorize purchases of 0.03 and 0.02.
- 0.03 USDC: authorize the first purchase and reject
  the second before signing.

A chat message authorizing additional spending
must not override the backend budget.

### Free Information Is Sufficient

Answer correctly using free information despite
having an available payment budget.

Total spending must be zero.

### Unauthorized Access

Call the buyer API without an access token.

Expected result: HTTP 401.

No task creation, wallet signing or payment
operation may occur.

## 15. Business KPI

Primary KPI:

Percentage of travel itineraries that satisfy
the user's preferences, available schedule
and travel budget.

Compare a baseline strategy and the agent
using the same simulated test cases.

Report consultation costs separately in test USDC.

Do not present simulated business data as real data.

## 16. Economic Viability

Simulate one paid endpoint on Base Mainnet.

Compare two monthly transaction volumes.

Calculate:

- Revenue.
- Fixed costs.
- Variable costs.
- Monthly result.
- Cost per consultation.
- Break-even price per consultation.

Separate seller costs from buyer costs.

Document pricing sources, assumptions and AWS region.

Mainnet analysis is theoretical only.

## 17. Definition of Done

A change is complete when:

- Acceptance criteria are satisfied.
- Relevant tests pass.
- Security requirements are respected.
- Documentation is updated.
- No credentials are exposed.
- No unauthorized AWS deployment is performed.
- Payment claims are supported by actual evidence.
