import * as cdk from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as lambda from 'aws-cdk-lib/aws-lambda';

import { AgentCoreStack } from '../lib/agentcore-stack';

describe('AgentCoreStack', () => {
  let template: Template;

  beforeAll(() => {
    const app = new cdk.App();

    const dependencies = new cdk.Stack(
      app,
      'TestDependencies',
      {
        env: {
          account: '123456789012',
          region: 'us-east-1',
        },
      },
    );

        new cdk.CfnResource(
      dependencies,
      'TestMetadata',
      {
        type: 'AWS::CloudFormation::WaitConditionHandle',
      },
    );

    const table = dynamodb.Table.fromTableArn(
      dependencies,
      'OperationalTable',
      'arn:aws:dynamodb:us-east-1:123456789012:table/smarttrip-operational',
    );

    const paymentFunction =
      lambda.Function.fromFunctionArn(
        dependencies,
        'PaymentFunction',
        'arn:aws:lambda:us-east-1:123456789012:function:smarttrip-payment-service',
      );

    const stack = new AgentCoreStack(
      app,
      'TestAgentCoreStack',
      {
        env: {
          account: '123456789012',
          region: 'us-east-1',
        },

        operationalTable: table,
        paymentFunction,
      },
    );

    template = Template.fromStack(stack);
  });

  test('creates one AgentCore runtime', () => {
    template.resourceCountIs(
      'AWS::BedrockAgentCore::Runtime',
      1,
    );

    template.hasResourceProperties(
      'AWS::BedrockAgentCore::Runtime',
      {
        AgentRuntimeName: 'smarttrip_agent',
      },
    );
  });

  test('uses IAM authentication without a custom authorizer', () => {
    template.hasResourceProperties(
      'AWS::BedrockAgentCore::Runtime',
      {
        AuthorizerConfiguration: Match.absent(),
      },
    );
  });

    test('allows the approved Bedrock inference profile', () => {
    const policies = template.findResources(
      'AWS::IAM::Policy',
    );

    const statements = Object.values(policies).flatMap(
      (policy) =>
        policy.Properties.PolicyDocument.Statement,
    );

    const bedrockStatements = statements.filter(
      (statement) => {
        const actions = Array.isArray(statement.Action)
          ? statement.Action
          : [statement.Action];

        return (
          statement.Effect === 'Allow' &&
          actions.includes('bedrock:InvokeModel')
        );
      },
    );

    expect(bedrockStatements).toHaveLength(1);

    const statement = bedrockStatements[0];

    expect(statement.Action).toEqual(
      expect.arrayContaining([
        'bedrock:InvokeModel',
        'bedrock:InvokeModelWithResponseStream',
      ]),
    );

    const resources = JSON.stringify(statement.Resource);

    expect(resources).toContain(
      'inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0',
    );

    expect(resources).toContain(
      'foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0',
    );

    expect(statement.Resource).toHaveLength(2);
  });

  test('allows read-only access to the operational table', () => {
    template.hasResourceProperties(
      'AWS::IAM::Policy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',
              Action: 'dynamodb:GetItem',
              Resource:
                'arn:aws:dynamodb:us-east-1:123456789012:table/smarttrip-operational',
            }),
          ]),
        },
      },
    );
  });

  test('allows invocation of the dedicated payment Lambda', () => {
    template.hasResourceProperties(
      'AWS::IAM::Policy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',
              Action: 'lambda:InvokeFunction',
              Resource:
                'arn:aws:lambda:us-east-1:123456789012:function:smarttrip-payment-service',
            }),
          ]),
        },
      },
    );
  });

  test('does not grant KMS or financial write permissions', () => {
    const policies = template.findResources(
      'AWS::IAM::Policy',
    );

    const actions: string[] = [];

    for (const policy of Object.values(policies)) {
      const statements =
        policy.Properties.PolicyDocument.Statement;

      for (const statement of statements) {
        if (statement.Effect !== 'Allow') {
          continue;
        }

        const granted = Array.isArray(statement.Action)
          ? statement.Action
          : [statement.Action];

        actions.push(...granted);
      }
    }

    expect(actions.length).toBeGreaterThan(0);

    expect(
      actions.filter((action) =>
        action.toLowerCase().startsWith('kms:'),
      ),
    ).toEqual([]);

    const dynamodbActions = actions
      .filter((action) =>
        action.toLowerCase().startsWith('dynamodb:'),
      )
      .sort();

    expect(dynamodbActions).toEqual([
      'dynamodb:GetItem',
      'dynamodb:PutItem',
    ]);

    expect(
      actions.filter((action) =>
        action.includes('*'),
      ),
    ).toEqual([]);
  });

  test('restricts invocation writes to non-financial keys', () => {
    const policies = template.findResources(
      'AWS::IAM::Policy',
    );

    const statements = Object.values(policies).flatMap(
      (policy) =>
        policy.Properties.PolicyDocument.Statement,
    );

    const writes = statements.filter((statement) => {
      const actions = Array.isArray(statement.Action)
        ? statement.Action
        : [statement.Action];

      return (
        statement.Effect === 'Allow' &&
        actions.includes('dynamodb:PutItem')
      );
    });

    expect(writes).toHaveLength(1);

    expect(writes[0].Resource).toEqual(
      'arn:aws:dynamodb:us-east-1:123456789012:table/smarttrip-operational',
    );

    expect(writes[0].Condition).toEqual({
      'ForAllValues:StringLike': {
        'dynamodb:LeadingKeys': ['INVOCATION#*'],
      },

      Null: {
        'dynamodb:LeadingKeys': 'false',
      },
    });
  });

  test('does not attach managed policies to the runtime role', () => {
    template.hasResourceProperties(
      'AWS::IAM::Role',
      {
        ManagedPolicyArns: Match.absent(),
      },
    );
  });

  test('does not expose a wallet key to the runtime', () => {
    template.hasResourceProperties(
      'AWS::BedrockAgentCore::Runtime',
      {
        EnvironmentVariables: Match.objectLike({
          BUYER_KMS_KEY_ID: Match.absent(),
          AWS_PROFILE: Match.absent(),
          SMARTTRIP_DEVELOPMENT_MODE: Match.absent(),
        }),
      },
    );
  });
});
