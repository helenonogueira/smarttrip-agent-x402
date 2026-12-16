import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';

export interface BuyerStackProps extends cdk.StackProps {
  readonly operationalTable: dynamodb.ITable;
  readonly agentRuntimeArn: string;
}

export class BuyerStack extends cdk.Stack {
  public readonly buyerFunction: lambda.DockerImageFunction;
  public readonly buyerUrl: lambda.FunctionUrl;

  constructor(
    scope: Construct,
    id: string,
    props: BuyerStackProps,
  ) {
    super(scope, id, props);

    const userPoolId = new cdk.CfnParameter(
      this,
      'CognitoUserPoolId',
      {
        type: 'String',
        allowedPattern: 'us-east-1_[a-zA-Z0-9]+',
      },
    );

    const clientId = new cdk.CfnParameter(
      this,
      'CognitoClientId',
      {
        type: 'String',
        allowedPattern: '[a-zA-Z0-9]+',
      },
    );

    const frontendUrl = new cdk.CfnParameter(
      this,
      'FrontendUrl',
      {
        type: 'String',
        allowedPattern: '(https://[^\\s]+|http://localhost:5173)',
      },
    );

    const buyerRole = new iam.Role(
      this,
      'BuyerExecutionRole',
      {
        assumedBy: new iam.ServicePrincipal(
          'lambda.amazonaws.com',
        ),
      },
    );

    buyerRole.addManagedPolicy(
      iam.ManagedPolicy.fromAwsManagedPolicyName(
        'service-role/AWSLambdaBasicExecutionRole',
      ),
    );

    buyerRole.addToPolicy(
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

    buyerRole.addToPolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,

        actions: [
          'bedrock-agentcore:InvokeAgentRuntime',
        ],

        resources: [
          props.agentRuntimeArn,
          `${props.agentRuntimeArn}/runtime-endpoint/DEFAULT`,
        ],
      }),
    );

    const logGroup = new logs.LogGroup(
      this,
      'BuyerLogGroup',
      {
        logGroupName: '/aws/lambda/smarttrip-buyer',
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      },
    );

    this.buyerFunction = new lambda.DockerImageFunction(
      this,
      'BuyerFunction',
      {
        functionName: 'smarttrip-buyer',

        code: lambda.DockerImageCode.fromImageAsset(
          path.join(__dirname, '../../buyer'),
          {
            file: 'Dockerfile.api',
            platform: ecrAssets.Platform.LINUX_AMD64,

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
        role: buyerRole,
        memorySize: 1024,
        timeout: cdk.Duration.minutes(15),
        reservedConcurrentExecutions: 2,
        logGroup,

        environment: {
          COGNITO_USER_POOL_ID:
            userPoolId.valueAsString,

          COGNITO_CLIENT_ID:
            clientId.valueAsString,

          OPERATIONAL_TABLE:
            props.operationalTable.tableName,

          FRONTEND_URL:
            frontendUrl.valueAsString,

          AGENT_RUNTIME_ARN:
            props.agentRuntimeArn,

          AWS_LWA_PORT: '8080',
          AWS_LWA_READINESS_CHECK_PATH: '/health',
          AWS_LWA_INVOKE_MODE: 'response_stream',
        },
      },
    );

    this.buyerUrl = this.buyerFunction.addFunctionUrl({
      authType: lambda.FunctionUrlAuthType.NONE,
      invokeMode: lambda.InvokeMode.RESPONSE_STREAM,
    });

    new cdk.CfnOutput(this, 'BuyerApiUrl', {
      value: this.buyerUrl.url,
    });

    new cdk.CfnOutput(this, 'BuyerFunctionArn', {
      value: this.buyerFunction.functionArn,
    });

    new cdk.CfnOutput(this, 'BuyerExecutionRoleArn', {
      value: buyerRole.roleArn,
    });
  }
}
