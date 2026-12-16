import * as cdk from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { StorageStack } from '../lib/storage-stack';

describe('StorageStack', () => {
  let template: Template;

  beforeEach(() => {
    const app = new cdk.App();
    const stack = new StorageStack(app, 'TestStorageStack');

    template = Template.fromStack(stack);
  });

  test('creates exactly one operational DynamoDB table', () => {
    template.resourceCountIs('AWS::DynamoDB::Table', 1);

    template.hasResourceProperties('AWS::DynamoDB::Table', {
      TableName: 'smarttrip-operational',
      BillingMode: 'PAY_PER_REQUEST',
    });
  });

  test('configures partition and sort keys', () => {
    template.hasResourceProperties('AWS::DynamoDB::Table', {
      AttributeDefinitions: [
        {
          AttributeName: 'pk',
          AttributeType: 'S',
        },
        {
          AttributeName: 'sk',
          AttributeType: 'S',
        },
      ],
      KeySchema: [
        {
          AttributeName: 'pk',
          KeyType: 'HASH',
        },
        {
          AttributeName: 'sk',
          KeyType: 'RANGE',
        },
      ],
    });
  });

  test('enables encryption and deletion protection', () => {
    template.hasResourceProperties('AWS::DynamoDB::Table', {
      DeletionProtectionEnabled: true,
      SSESpecification: {
        SSEEnabled: true,
      },
    });
  });

  test('retains financial records on deletion or replacement', () => {
    template.hasResource('AWS::DynamoDB::Table', {
      DeletionPolicy: 'Retain',
      UpdateReplacePolicy: 'Retain',
    });
  });

  test('exports operational table name and ARN', () => {
    template.hasOutput('OperationalTableName', {});
    template.hasOutput('OperationalTableArn', {});
  });
});
