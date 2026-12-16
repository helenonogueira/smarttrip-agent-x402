import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { Match, Template } from 'aws-cdk-lib/assertions';

import { SellerStack } from '../lib/seller-stack';
import { BuyerStack } from '../lib/buyer-stack';

const env = {
  account: '123456789012',
  region: 'us-east-1',
};

const runtimeArn =
  'arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/smarttrip_agent-Test123';

function createSellerTemplate(): Template {
  const app = new cdk.App();

  const stack = new SellerStack(app, 'TestSeller', {
    env,
  });

  return Template.fromStack(stack);
}

function createBuyerTemplate(): Template {
  const app = new cdk.App();

  const dependencies = new cdk.Stack(
    app,
    'TestDependencies',
    { env },
  );

  const table = dynamodb.Table.fromTableArn(
    dependencies,
    'OperationalTable',
    'arn:aws:dynamodb:us-east-1:123456789012:table/smarttrip-operational',
  );

  const stack = new BuyerStack(app, 'TestBuyer', {
    env,
    operationalTable: table,
    agentRuntimeArn: runtimeArn,
  });

  return Template.fromStack(stack);
}

function getPolicyStatements(template: Template) {
  return Object.values(
    template.findResources('AWS::IAM::Policy'),
  ).flatMap(
    (resource) =>
      resource.Properties.PolicyDocument.Statement,
  );
}

function getActions(template: Template): string[] {
  return getPolicyStatements(template).flatMap(
    (statement) => statement.Action,
  );
}

describe('Seller hosting stack', () => {
  let template: Template;

  beforeAll(() => {
    template = createSellerTemplate();
  });

  test('deploys a production Docker Lambda', () => {
    template.hasResourceProperties(
      'AWS::Lambda::Function',
      {
        FunctionName: 'smarttrip-seller',
        PackageType: 'Image',
        Architectures: ['x86_64'],
        MemorySize: 512,
        Timeout: 120,
        ReservedConcurrentExecutions: 5,
      },
    );
  });

  test('exposes a public buffered HTTPS endpoint', () => {
    template.hasResourceProperties(
      'AWS::Lambda::Url',
      {
        AuthType: 'NONE',
        InvokeMode: 'BUFFERED',
      },
    );
  });

  test('configures production x402 on Base Sepolia', () => {
    template.hasResourceProperties(
      'AWS::Lambda::Function',
      {
        Environment: {
          Variables: Match.objectLike({
            APP_ENV: 'production',
            NODE_ENV: 'production',
            SELLER_HOST: '0.0.0.0',
            SELLER_PORT: '8080',
            X402_VERSION: '2',
            X402_NETWORK: 'eip155:84532',
            X402_FACILITATOR_URL:
              'https://x402.org/facilitator',
            SELLER_WALLET_ADDRESS: {
              Ref: 'SellerWalletAddress',
            },
          }),
        },
      },
    );
  });

  test('does not grant financial or agent permissions', () => {
    const actions = getActions(template);

    expect(
      actions.some((action) =>
        /^(kms|dynamodb|bedrock|bedrock-agentcore):/.test(
          action,
        ),
      ),
    ).toBe(false);
  });

  test('retains application logs for seven days', () => {
    template.hasResourceProperties(
      'AWS::Logs::LogGroup',
      {
        LogGroupName: '/aws/lambda/smarttrip-seller',
        RetentionInDays: 7,
      },
    );
  });
});

describe('Buyer hosting stack', () => {
  let template: Template;

  beforeAll(() => {
    template = createBuyerTemplate();
  });

  test('deploys a Docker Lambda with extended timeout', () => {
    template.hasResourceProperties(
      'AWS::Lambda::Function',
      {
        FunctionName: 'smarttrip-buyer',
        PackageType: 'Image',
        Architectures: ['x86_64'],
        MemorySize: 1024,
        Timeout: 900,
        ReservedConcurrentExecutions: 2,
      },
    );
  });

  test('exposes a response streaming HTTPS endpoint', () => {
    template.hasResourceProperties(
      'AWS::Lambda::Url',
      {
        AuthType: 'NONE',
        InvokeMode: 'RESPONSE_STREAM',
      },
    );
  });

  test('requires production Cognito and AgentCore configuration', () => {
    template.hasResourceProperties(
      'AWS::Lambda::Function',
      {
        Environment: {
          Variables: Match.objectLike({
            COGNITO_USER_POOL_ID: {
              Ref: 'CognitoUserPoolId',
            },
            COGNITO_CLIENT_ID: {
              Ref: 'CognitoClientId',
            },
            FRONTEND_URL: {
              Ref: 'FrontendUrl',
            },
            AGENT_RUNTIME_ARN: runtimeArn,
            AWS_LWA_INVOKE_MODE: 'response_stream',
            AWS_PROFILE: Match.absent(),
            SMARTTRIP_DEVELOPMENT_MODE: Match.absent(),
            BUYER_KMS_KEY_ID: Match.absent(),
          }),
        },
      },
    );
  });

  test('restricts DynamoDB access to the operational table', () => {
    template.hasResourceProperties(
      'AWS::IAM::Policy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',
              Action: Match.arrayWith([
                'dynamodb:GetItem',
                'dynamodb:PutItem',
                'dynamodb:UpdateItem',
              ]),
              Resource:
                'arn:aws:dynamodb:us-east-1:123456789012:table/smarttrip-operational',
            }),
          ]),
        },
      },
    );
  });

  test('restricts AgentCore invocation to the configured runtime', () => {
    template.hasResourceProperties(
      'AWS::IAM::Policy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',
              Action:
                'bedrock-agentcore:InvokeAgentRuntime',
              Resource: [
                runtimeArn,
                `${runtimeArn}/runtime-endpoint/DEFAULT`,
              ],
            }),
          ]),
        },
      },
    );
  });

  test('does not grant KMS or direct payment invocation', () => {
    const actions = getActions(template);

    expect(
      actions.some((action) =>
        /^(kms|bedrock):/.test(action),
      ),
    ).toBe(false);

    expect(actions).not.toContain(
      'lambda:InvokeFunction',
    );

    expect(actions).not.toContain('*');
  });

  test('retains application logs for seven days', () => {
    template.hasResourceProperties(
      'AWS::Logs::LogGroup',
      {
        LogGroupName: '/aws/lambda/smarttrip-buyer',
        RetentionInDays: 7,
      },
    );
  });
});
