import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ecrAssets from 'aws-cdk-lib/aws-ecr-assets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import { Construct } from 'constructs';

export interface AgentCoreStackProps extends cdk.StackProps {
  readonly operationalTable: dynamodb.ITable;
  readonly paymentFunction: lambda.IFunction;
}

export class AgentCoreStack extends cdk.Stack {
  public readonly runtime: agentcore.Runtime;

  constructor(
    scope: Construct,
    id: string,
    props: AgentCoreStackProps,
  ) {
    super(scope, id, props);

    const sellerBaseUrl = new cdk.CfnParameter(
      this,
      'SellerBaseUrl',
      {
        type: 'String',
        description: 'HTTPS endpoint of the deployed Seller API',
        allowedPattern: 'https://[^\\s]+',
      },
    );

    const modelId =
      'anthropic.claude-haiku-4-5-20251001-v1:0';

    const inferenceProfileId = `us.${modelId}`;

    const image = new ecrAssets.DockerImageAsset(
      this,
      'AgentRuntimeImage',
      {
        directory: path.join(__dirname, '../../buyer'),
        file: 'Dockerfile.agentcore',
        platform: ecrAssets.Platform.LINUX_ARM64,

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
    );

    const artifact =
      agentcore.AgentRuntimeArtifact.fromEcrRepository(
        image.repository,
        image.imageTag,
      );

    this.runtime = new agentcore.Runtime(
      this,
      'TravelAgentRuntime',
      {
        runtimeName: 'smarttrip_agent',

        agentRuntimeArtifact: artifact,

        environmentVariables: {
          OPERATIONAL_TABLE:
            props.operationalTable.tableName,

          PAYMENT_FUNCTION_NAME:
            props.paymentFunction.functionName,

          SELLER_BASE_URL:
            sellerBaseUrl.valueAsString,

          BEDROCK_MODEL_ID:
            inferenceProfileId,
        },

        lifecycleConfiguration: {
          idleRuntimeSessionTimeout:
            cdk.Duration.minutes(5),

          maxLifetime:
            cdk.Duration.hours(1),
        },
      },
    );

    // 1. Bedrock model invocation.
    this.runtime.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,

        actions: [
          'bedrock:InvokeModel',
          'bedrock:InvokeModelWithResponseStream',
        ],

        resources: [
          `arn:${this.partition}:bedrock:${this.region}:${this.account}:inference-profile/${inferenceProfileId}`,

          `arn:${this.partition}:bedrock:us-*::foundation-model/${modelId}`,
        ],
      }),
    );

    // 2. Read operational task state.
    this.runtime.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,

        actions: [
          'dynamodb:GetItem',
        ],

        resources: [
          props.operationalTable.tableArn,
        ],
      }),
    );

    // 3. Persist exclusive runtime invocation claims.
    this.runtime.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,

        actions: [
          'dynamodb:PutItem',
        ],

        resources: [
          props.operationalTable.tableArn,
        ],

        conditions: {
          'ForAllValues:StringLike': {
            'dynamodb:LeadingKeys': [
              'INVOCATION#*',
            ],
          },

          Null: {
            'dynamodb:LeadingKeys': 'false',
          },
        },
      }),
    );

    // 4. Invoke the dedicated financial service.
    this.runtime.addToRolePolicy(
      new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,

        actions: [
          'lambda:InvokeFunction',
        ],

        resources: [
          props.paymentFunction.functionArn,
        ],
      }),
    );

    new cdk.CfnOutput(
      this,
      'AgentRuntimeArn',
      {
        value: this.runtime.agentRuntimeArn,
      },
    );

    new cdk.CfnOutput(
      this,
      'AgentRuntimeExecutionRoleArn',
      {
        value: this.runtime.role.roleArn,
      },
    );

    new cdk.CfnOutput(
      this,
      'AgentRuntimeImageUri',
      {
        value: image.imageUri,
      },
    );
  }
}
