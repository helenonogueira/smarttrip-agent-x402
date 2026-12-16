import * as cdk from 'aws-cdk-lib';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';

import { Construct } from 'constructs';

export class FrontendStack extends cdk.Stack {
  public readonly frontendBucket: s3.Bucket;

  public readonly distribution: cloudfront.Distribution;

  constructor(
    scope: Construct,
    id: string,
    props?: cdk.StackProps,
  ) {
    super(scope, id, props);

    this.frontendBucket = new s3.Bucket(
      this,
      'FrontendBucket',
      {
        encryption: s3.BucketEncryption.S3_MANAGED,

        blockPublicAccess:
          s3.BlockPublicAccess.BLOCK_ALL,

        objectOwnership:
          s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,

        enforceSSL: true,

        removalPolicy: cdk.RemovalPolicy.RETAIN,
      },
    );

    this.distribution = new cloudfront.Distribution(
      this,
      'FrontendDistribution',
      {
        comment: 'SmartTrip production frontend',

        defaultRootObject: 'index.html',

        enabled: true,

        priceClass:
          cloudfront.PriceClass.PRICE_CLASS_100,

        httpVersion:
          cloudfront.HttpVersion.HTTP2_AND_3,

        defaultBehavior: {
          origin:
            origins.S3BucketOrigin.withOriginAccessControl(
              this.frontendBucket,
            ),

          viewerProtocolPolicy:
            cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,

          allowedMethods:
            cloudfront.AllowedMethods.ALLOW_GET_HEAD,

          cachedMethods:
            cloudfront.CachedMethods.CACHE_GET_HEAD,

          cachePolicy:
            cloudfront.CachePolicy.CACHING_OPTIMIZED,

          responseHeadersPolicy:
            cloudfront.ResponseHeadersPolicy.SECURITY_HEADERS,

          compress: true,
        },
      },
    );

    new cdk.CfnOutput(this, 'FrontendBucketName', {
      value: this.frontendBucket.bucketName,
    });

    new cdk.CfnOutput(this, 'FrontendDistributionId', {
      value: this.distribution.distributionId,
    });

    new cdk.CfnOutput(this, 'FrontendUrl', {
      value:
        `https://${this.distribution.distributionDomainName}`,
    });
  }
}
