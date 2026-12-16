import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';

export interface PaymentStackProps extends cdk.StackProps {
  readonly operationalTable: dynamodb.ITable;
}

export class PaymentStack extends cdk.Stack {
  public readonly paymentFunction: lambda.DockerImageFunction;

  constructor(
    scope: Construct,
    id: string,
    props: PaymentStackProps,
  ) {
    super(scope, id, props);

    const walletKeyArn = new cdk.CfnParameter(
      this,
      'WalletKeyArn',
      {
        type: 'String',
        description: 'ARN of the existing SmartTrip wallet KMS key',
        allowedPattern:
          'arn:aws:kms:us-east-1:[0-9]{12}:key/[a-fA-F0-9-]+',
      },
    );

    const sellerBaseUrl = new cdk.CfnParameter(
      this,
      'SellerBaseUrl',
      {
        type: 'String',
        description: 'HTTPS endpoint of the deployed Seller API',
        allowedPattern: 'https://[^\\s]+',
      },
    );

    const sellerWalletAddress = new cdk.CfnParameter(
      this,
      'SellerWalletAddress',
      {
        type: 'String',
        description: 'Authorized Seller wallet address',
        allowedPattern: '0x[a-fA-F0-9]{40}',
      },
    );

    const paymentRole = new iam.Role(
      this,
      'PaymentExecutionRole',
      {
        assumedBy: new iam.ServicePrincipal(
          'lambda.amazonaws.com',
        ),
      },
    );

    paymentRole.addManagedPolicy(
      iam.ManagedPolicy.fromAwsManagedPolicyName(
        'service-role/AWSLambdaBasicExecutionRole',
      ),
    );

    paymentRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'kms:GetPublicKey',
          'kms:Sign',
        ],
        resources: [
          walletKeyArn.valueAsString,
        ],
      }),
    );

    paymentRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: [
          'dynamodb:GetItem',
          'dynamodb:PutItem',
          'dynamodb:UpdateItem',
          'dynamodb:DeleteItem',
          'dynamodb:Query',
          'dynamodb:ConditionCheckItem',
        ],
        resources: [
          props.operationalTable.tableArn,
        ],
      }),
    );

    const logGroup = new logs.LogGroup(
      this,
      'PaymentLogGroup',
      {
        logGroupName:
          '/aws/lambda/smarttrip-payment-service',
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      },
    );

    this.paymentFunction =
      new lambda.DockerImageFunction(
        this,
        'PaymentFunction',
        {
          functionName: 'smarttrip-payment-service',

          code: lambda.DockerImageCode.fromImageAsset(
            path.join(__dirname, '../../buyer'),
            {
              file: 'Dockerfile.payment',
              platform: ecrAssets.Platform.LINUX_AMD64,
              buildArgs: {
            BUILDKIT_INLINE_CACHE: '0',
            },
              exclude: [
                '.venv',
                'data',
                'tests',
                'coverage',
                '.pytest_cache',
                '.mypy_cache',
                '.ruff_cache',
                '**/__pycache__',
                '**/*.pyc',
                '.env',
                '.env.*',
              ],
            },
          ),

          architecture: lambda.Architecture.X86_64,
          role: paymentRole,
          memorySize: 512,
          timeout: cdk.Duration.minutes(5),
          logGroup,

          environment: {
            OPERATIONAL_TABLE:
              props.operationalTable.tableName,

            BUYER_KMS_KEY_ID:
              walletKeyArn.valueAsString,

            SELLER_BASE_URL:
              sellerBaseUrl.valueAsString,

            SELLER_WALLET_ADDRESS:
              sellerWalletAddress.valueAsString,
          },
        },
      );

    new cdk.CfnOutput(
      this,
      'PaymentFunctionName',
      {
        value: this.paymentFunction.functionName,
      },
    );

    new cdk.CfnOutput(
      this,
      'PaymentFunctionArn',
      {
        value: this.paymentFunction.functionArn,
      },
    );

    new cdk.CfnOutput(
      this,
      'PaymentExecutionRoleArn',
      {
        value: paymentRole.roleArn,
      },
    );
  }
}
