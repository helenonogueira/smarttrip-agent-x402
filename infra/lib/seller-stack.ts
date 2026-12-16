import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';

export class SellerStack extends cdk.Stack {
  public readonly sellerFunction: lambda.DockerImageFunction;
  public readonly sellerUrl: lambda.FunctionUrl;

  constructor(
    scope: Construct,
    id: string,
    props?: cdk.StackProps,
  ) {
    super(scope, id, props);

    const sellerWalletAddress = new cdk.CfnParameter(
      this,
      'SellerWalletAddress',
      {
        type: 'String',
        description: 'Public Seller wallet address',
        allowedPattern: '0x[a-fA-F0-9]{40}',
      },
    );

    const frontendUrl = new cdk.CfnParameter(
      this,
      'FrontendUrl',
      {
        type: 'String',
        description: 'Authorized frontend origin',
        allowedPattern: '(https://[^\\s]+|http://localhost:5173)',
      },
    );

    const logGroup = new logs.LogGroup(
      this,
      'SellerLogGroup',
      {
        logGroupName: '/aws/lambda/smarttrip-seller',
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      },
    );

    this.sellerFunction = new lambda.DockerImageFunction(
      this,
      'SellerFunction',
      {
        functionName: 'smarttrip-seller',

        code: lambda.DockerImageCode.fromImageAsset(
          path.join(__dirname, '../../seller'),
          {
            file: 'Dockerfile',
            platform: ecrAssets.Platform.LINUX_AMD64,

            exclude: [
              'node_modules',
              'dist',
              'coverage',
              'tests',
              '.env',
              '.env.*',
            ],
          },
        ),

        architecture: lambda.Architecture.X86_64,
        memorySize: 512,
        timeout: cdk.Duration.seconds(120),
        reservedConcurrentExecutions: 5,
        logGroup,

        environment: {
          APP_ENV: 'production',
          NODE_ENV: 'production',
          SELLER_HOST: '0.0.0.0',
          SELLER_PORT: '8080',
          FRONTEND_URL: frontendUrl.valueAsString,
          LOG_LEVEL: 'INFO',

          X402_VERSION: '2',
          X402_NETWORK: 'eip155:84532',
          X402_FACILITATOR_URL:
            'https://x402.org/facilitator',

          SELLER_WALLET_ADDRESS:
            sellerWalletAddress.valueAsString,

          AWS_LWA_PORT: '8080',
          AWS_LWA_READINESS_CHECK_PATH: '/health',
          AWS_LWA_INVOKE_MODE: 'buffered',
        },
      },
    );

    this.sellerUrl = this.sellerFunction.addFunctionUrl({
      authType: lambda.FunctionUrlAuthType.NONE,
      invokeMode: lambda.InvokeMode.BUFFERED,
    });

    new cdk.CfnOutput(this, 'SellerApiUrl', {
      value: this.sellerUrl.url,
    });

    new cdk.CfnOutput(this, 'SellerFunctionArn', {
      value: this.sellerFunction.functionArn,
    });
  }
}
