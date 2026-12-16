import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { Construct } from 'constructs';

export class StorageStack extends cdk.Stack {
  public readonly operationalTable: dynamodb.Table;

  constructor(
    scope: Construct,
    id: string,
    props?: cdk.StackProps,
  ) {
    super(scope, id, props);

    this.operationalTable = new dynamodb.Table(
      this,
      'OperationalTable',
      {
        tableName: 'smarttrip-operational',
        partitionKey: {
          name: 'pk',
          type: dynamodb.AttributeType.STRING,
        },
        sortKey: {
          name: 'sk',
          type: dynamodb.AttributeType.STRING,
        },
        billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
        encryption: dynamodb.TableEncryption.AWS_MANAGED,
        removalPolicy: cdk.RemovalPolicy.RETAIN,
        deletionProtection: true,
      },
    );

    new cdk.CfnOutput(this, 'OperationalTableName', {
      value: this.operationalTable.tableName,
    });

    new cdk.CfnOutput(this, 'OperationalTableArn', {
      value: this.operationalTable.tableArn,
    });
  }
}
