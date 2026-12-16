#!/usr/bin/env node

import * as cdk from 'aws-cdk-lib/core';

import { AuthStack } from '../lib/auth-stack';
import { StorageStack } from '../lib/storage-stack';
import { PaymentStack } from '../lib/payment-stack';
import { AgentCoreStack } from '../lib/agentcore-stack';
import { SellerStack } from '../lib/seller-stack';
import { BuyerStack } from '../lib/buyer-stack';
import { FrontendStack } from '../lib/frontend-stack';

const app = new cdk.App();

const env = {
  account: process.env.CDK_DEFAULT_ACCOUNT,
  region: 'us-east-1',
};

new AuthStack(app, 'smarttrip-auth', {
  env,
});

const storage = new StorageStack(
  app,
  'smarttrip-storage',
  {
    env,
  },
);

new FrontendStack(
  app,
  'smarttrip-frontend',
  {
    env,
  },
);

new SellerStack(
  app,
  'smarttrip-seller',
  {
    env,
  },
);

const payment = new PaymentStack(
  app,
  'smarttrip-payment',
  {
    env,

    operationalTable:
      storage.operationalTable,
  },
);

const agentCore = new AgentCoreStack(
  app,
  'smarttrip-agentcore',
  {
    env,

    operationalTable:
      storage.operationalTable,

    paymentFunction:
      payment.paymentFunction,
  },
);

new BuyerStack(
  app,
  'smarttrip-buyer',
  {
    env,

    operationalTable:
      storage.operationalTable,

    agentRuntimeArn:
      agentCore.runtime.agentRuntimeArn,
  },
);
