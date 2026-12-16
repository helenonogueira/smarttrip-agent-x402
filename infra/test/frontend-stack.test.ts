import * as cdk from 'aws-cdk-lib';

import {
  Match,
  Template,
} from 'aws-cdk-lib/assertions';

import {
  FrontendStack,
} from '../lib/frontend-stack';

describe('FrontendStack', () => {
  let template: Template;

  beforeAll(() => {
    const app = new cdk.App();

    const stack = new FrontendStack(
      app,
      'TestFrontend',
      {
        env: {
          account: '123456789012',
          region: 'us-east-1',
        },
      },
    );

    template = Template.fromStack(stack);
  });

  test('creates a private encrypted S3 bucket', () => {
    template.resourceCountIs(
      'AWS::S3::Bucket',
      1,
    );

    template.hasResourceProperties(
      'AWS::S3::Bucket',
      {
        BucketEncryption: {
          ServerSideEncryptionConfiguration: [
            {
              ServerSideEncryptionByDefault: {
                SSEAlgorithm: 'AES256',
              },
            },
          ],
        },

        PublicAccessBlockConfiguration: {
          BlockPublicAcls: true,
          BlockPublicPolicy: true,
          IgnorePublicAcls: true,
          RestrictPublicBuckets: true,
        },

        OwnershipControls: {
          Rules: [
            {
              ObjectOwnership:
                'BucketOwnerEnforced',
            },
          ],
        },

        WebsiteConfiguration: Match.absent(),
      },
    );
  });

  test('denies insecure S3 transport', () => {
    template.hasResourceProperties(
      'AWS::S3::BucketPolicy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Deny',

              Action: 's3:*',

              Condition: {
                Bool: {
                  'aws:SecureTransport': 'false',
                },
              },
            }),
          ]),
        },
      },
    );
  });

  test('creates signed CloudFront origin access control', () => {
    template.resourceCountIs(
      'AWS::CloudFront::OriginAccessControl',
      1,
    );

    template.hasResourceProperties(
      'AWS::CloudFront::OriginAccessControl',
      {
        OriginAccessControlConfig: {
          OriginAccessControlOriginType: 's3',
          SigningBehavior: 'always',
          SigningProtocol: 'sigv4',
        },
      },
    );
  });

  test('restricts CloudFront origin access to object reads', () => {
    template.hasResourceProperties(
      'AWS::S3::BucketPolicy',
      {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({
              Effect: 'Allow',

              Principal: {
                Service: 'cloudfront.amazonaws.com',
              },

              Action: 's3:GetObject',

              Condition: {
                StringEquals: {
                  'AWS:SourceArn': Match.anyValue(),
                },
              },
            }),
          ]),
        },
      },
    );
  });

  test('creates an HTTPS CloudFront distribution', () => {
    template.resourceCountIs(
      'AWS::CloudFront::Distribution',
      1,
    );

    template.hasResourceProperties(
      'AWS::CloudFront::Distribution',
      {
        DistributionConfig: {
          Enabled: true,

          DefaultRootObject: 'index.html',

          PriceClass: 'PriceClass_100',

          DefaultCacheBehavior: {
            ViewerProtocolPolicy:
              'redirect-to-https',

            AllowedMethods: [
              'GET',
              'HEAD',
            ],

            Compress: true,

            CachePolicyId: Match.anyValue(),

            ResponseHeadersPolicyId:
              Match.anyValue(),
          },

          Origins: Match.arrayWith([
            Match.objectLike({
              OriginAccessControlId:
                Match.anyValue(),

              S3OriginConfig:
                Match.anyValue(),
            }),
          ]),
        },
      },
    );
  });

  test('exports frontend deployment configuration', () => {
    template.hasOutput(
      'FrontendBucketName',
      {
        Value: Match.anyValue(),
      },
    );

    template.hasOutput(
      'FrontendDistributionId',
      {
        Value: Match.anyValue(),
      },
    );

    template.hasOutput(
      'FrontendUrl',
      {
        Value: Match.anyValue(),
      },
    );
  });
});
