#!/usr/bin/env node

import * as cdk from 'aws-cdk-lib/core';
import { AuthStack } from '../lib/auth-stack';

const app = new cdk.App();

new AuthStack(app, 'smarttrip-auth', {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: 'us-east-1',
  },
});
