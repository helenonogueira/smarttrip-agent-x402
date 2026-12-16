import * as cdk from 'aws-cdk-lib';
import { Match, Template } from 'aws-cdk-lib/assertions';
import { StorageStack } from '../lib/storage-stack';
import { PaymentStack } from '../lib/payment-stack';

function createTemplate(): Template {
  const app = new cdk.App();

  const storage = new StorageStack(
    app,
    'TestStorage',
  );

  const payment = new PaymentStack(
    app,
    'TestPayment',
    {
      operationalTable: storage.operationalTable,
    },
  );

  return Template.fromStack(payment);
}

describe('PaymentStack', () => {
  test('creates a dedicated payment Lambda', () => {
    const template = createTemplate();

    template.resourceCountIs(
      'AWS::Lambda::Function',
      1,
    );

    template.hasResourceProperties(
      'AWS::Lambda::Function',
      {
        FunctionName: 'smarttrip-payment-service',
        PackageType: 'Image',
        Architectures: ['x86_64'],
        MemorySize: 512,
        Timeout: 300,
      },
    );
  });

  test('restricts KMS access to the configured wallet key', () => {
    const template = createTemplate();

    template.hasResourceProperties(
      'AWS::IAM::Policy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',
              Action: [
                'kms:GetPublicKey',
                'kms:Sign',
              ],
              Resource: {
                Ref: 'WalletKeyArn',
              },
            }),
          ]),
        },
      },
    );
  });

  test('uses a dedicated Lambda execution role', () => {
    const template = createTemplate();

    template.hasResourceProperties(
      'AWS::IAM::Role',
      {
        AssumeRolePolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',
              Action: 'sts:AssumeRole',
              Principal: {
                Service: 'lambda.amazonaws.com',
              },
            }),
          ]),
        },
      },
    );
  });

  test('does not expose a public payment endpoint', () => {
    const template = createTemplate();

    template.resourceCountIs(
      'AWS::Lambda::Url',
      0,
    );

    template.resourceCountIs(
      'AWS::Lambda::Permission',
      0,
    );

    template.resourceCountIs(
      'AWS::ApiGateway::RestApi',
      0,
    );

    template.resourceCountIs(
      'AWS::ApiGatewayV2::Api',
      0,
    );
  });

  test('retains payment logs for seven days', () => {
    const template = createTemplate();

    template.hasResourceProperties(
      'AWS::Logs::LogGroup',
      {
        LogGroupName:
          '/aws/lambda/smarttrip-payment-service',
        RetentionInDays: 7,
      },
    );
  });
});
