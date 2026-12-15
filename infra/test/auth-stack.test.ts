import * as cdk from 'aws-cdk-lib/core';
import { Match, Template } from 'aws-cdk-lib/assertions';
import { AuthStack } from '../lib/auth-stack';

describe('SmartTrip AuthStack', () => {
  const app = new cdk.App();
  const stack = new AuthStack(app, 'TestAuthStack');
  const template = Template.fromStack(stack);

  test('creates an invitation-only user pool', () => {
    template.resourceCountIs('AWS::Cognito::UserPool', 1);

    template.hasResourceProperties('AWS::Cognito::UserPool', {
      UserPoolName: 'smarttrip-users',
      AdminCreateUserConfig: {
        AllowAdminCreateUserOnly: true,
      },
      UsernameAttributes: ['email'],
      AutoVerifiedAttributes: ['email'],
    });
  });

  test('creates a secure public application client', () => {
    template.resourceCountIs('AWS::Cognito::UserPoolClient', 1);

    template.hasResourceProperties('AWS::Cognito::UserPoolClient', {
      ClientName: 'smarttrip-frontend',
      GenerateSecret: false,
      PreventUserExistenceErrors: 'ENABLED',
      EnableTokenRevocation: true,
      ExplicitAuthFlows: Match.arrayWith([
        'ALLOW_USER_SRP_AUTH',
      ]),
    });
  });

  test('exports authentication configuration', () => {
    template.hasOutput('UserPoolId', {
      Value: Match.anyValue(),
    });

    template.hasOutput('UserPoolClientId', {
      Value: Match.anyValue(),
    });

    template.hasOutput('Region', {
      Value: Match.anyValue(),
    });
  });
});
