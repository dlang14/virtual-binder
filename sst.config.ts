/// <reference path="./.sst/platform/config.d.ts" />

// Hosted Virtual Binder. OpenTofu (infra/) owns the data, sign-in, secrets and DNS zone and
// publishes their ids under /virtual-binder/<stage>/ in SSM; this file adds the API, the page
// builder and the site. Apply infra/ for the same stage first. See docs/hosting.md.

export default $config({
  async app(input) {
    // Deploys only go to the expected account. The id stays out of git: VB_AWS_ACCOUNT_ID or a
    // gitignored .aws-account-id file. The AWS provider refuses any other account.
    const { existsSync, readFileSync } = await import("node:fs");
    const accountId = (
      process.env.VB_AWS_ACCOUNT_ID ??
      (existsSync(".aws-account-id") ? readFileSync(".aws-account-id", "utf8") : "")
    ).trim();
    if (!/^\d{12}$/.test(accountId))
      throw new Error(
        "Set the 12-digit AWS account id to deploy to in VB_AWS_ACCOUNT_ID or .aws-account-id (see docs/hosting.md).",
      );
    return {
      name: "virtual-binder",
      home: "aws",
      removal: input?.stage === "prod" ? "retain" : "remove",
      protect: input?.stage === "prod",
      providers: {
        aws: {
          region: "us-east-1",
          profile: process.env.AWS_PROFILE ?? "dlang-sandbox",
          allowedAccountIds: [accountId],
        },
      },
    };
  },
  async run() {
    const stage = $app.stage;
    const prefix = `/virtual-binder/${stage}`;
    const param = async (name: string) =>
      (await aws.ssm.getParameter({ name: `${prefix}/${name}` })).value;
    // Optional: "" until the backup secret's SSM parameter exists (after the next tofu apply).
    const optionalParam = (name: string) =>
      aws.ssm.getParameter({ name: `${prefix}/${name}` }).then(
        (p) => p.value,
        () => "",
      );
    const justtcgBackupSecretArn = await optionalParam("justtcg_backup_secret_arn");
    const [
      tableName,
      tableArn,
      bucketName,
      bucketArn,
      userPoolId,
      userPoolArn,
      clientId,
      justtcgSecretArn,
      pkmnpricesSecretArn,
      zoneId,
      domainName,
    ] = await Promise.all(
      [
        "table_name",
        "table_arn",
        "bucket_name",
        "bucket_arn",
        "user_pool_id",
        "user_pool_arn",
        "user_pool_client_id",
        "justtcg_secret_arn",
        "pkmnprices_secret_arn",
        "hosted_zone_id",
        "domain_name",
      ].map(param),
    );
    const region = aws.getRegionOutput().name;
    const account = aws.getCallerIdentityOutput().accountId;

    const shared = {
      TABLE_NAME: tableName,
      BUCKET_NAME: bucketName,
      USER_POOL_ID: userPoolId,
      USER_POOL_CLIENT_ID: clientId,
      REFRESH_DAILY_LIMIT: process.env.REFRESH_DAILY_LIMIT ?? "3",
      REQUEST_DAILY_LIMIT: process.env.REQUEST_DAILY_LIMIT ?? "65",
      FULL_MAX_JUSTTCG_REQUESTS: process.env.FULL_MAX_JUSTTCG_REQUESTS ?? "30",
    };
    // Without s3:ListBucket, S3 answers a read of a missing key (a new user's collection, the first
    // shared cache) with 403 instead of 404. A prefix-conditioned grant doesn't help: GetObject
    // requests carry no s3:prefix. Listing exposes key names only, in this app's own bucket.
    const listBucket = { actions: ["s3:ListBucket"], resources: [bucketArn] };
    const tableAccess = {
      actions: ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"],
      resources: [tableArn],
    };
    // The build scripts ride along next to the Python package (vb_hosted finds them).
    const scripts = [{ from: "scripts", to: "scripts" }];

    // Turns one user's CSV into their binder-data.js. Builds are already one at a time per user
    // (DynamoDB lock) and capped per run; BUILDER_RESERVED_CONCURRENCY optionally caps all users
    // together. Unset by default: new accounts' 10-concurrency quota can't spare a reservation.
    const reserved = Number(process.env.BUILDER_RESERVED_CONCURRENCY ?? "");
    const builder = new sst.aws.Function("Builder", {
      handler: "hosted/vb_hosted/builder.handler",
      runtime: "python3.12",
      architecture: "arm64",
      memory: "1024 MB",
      timeout: "15 minutes",
      ...(Number.isInteger(reserved) && reserved > 0
        ? { concurrency: { reserved } }
        : {}),
      copyFiles: scripts,
      environment: {
        ...shared,
        JUSTTCG_SECRET_ARN: justtcgSecretArn,
        ...(justtcgBackupSecretArn ? { JUSTTCG_BACKUP_SECRET_ARN: justtcgBackupSecretArn } : {}),
        PKMNPRICES_SECRET_ARN: pkmnpricesSecretArn,
      },
      permissions: [
        tableAccess,
        listBucket,
        {
          actions: ["s3:GetObject", "s3:PutObject"],
          resources: [$interpolate`${bucketArn}/users/*`, $interpolate`${bucketArn}/shared/*`],
        },
        {
          actions: ["secretsmanager:GetSecretValue"],
          resources: [justtcgSecretArn, pkmnpricesSecretArn, ...(justtcgBackupSecretArn ? [justtcgBackupSecretArn] : [])],
        },
        // Self-invoke to continue an upload's image fill. Its own ARN would be a cycle with its role;
        // SST names it <app>-<stage>-BuilderFunction-<random>.
        {
          actions: ["lambda:InvokeFunction"],
          resources: [
            $interpolate`arn:aws:lambda:${region}:${account}:function:${$app.name}-${$app.stage}-BuilderFunction-*`,
          ],
        },
      ],
    });

    const apiFn = new sst.aws.Function("ApiHandler", {
      handler: "hosted/vb_hosted/api.handler",
      runtime: "python3.12",
      architecture: "arm64",
      memory: "512 MB",
      timeout: "29 seconds",
      copyFiles: scripts,
      environment: {
        ...shared,
        BUILDER_FUNCTION: builder.name,
        JUSTTCG_SECRET_ARN: justtcgSecretArn,
        ...(justtcgBackupSecretArn ? { JUSTTCG_BACKUP_SECRET_ARN: justtcgBackupSecretArn } : {}),
      },
      permissions: [
        tableAccess,
        // Trades (trades.py): a person's trades are one Query; the two copies of a trade are written in one
        // TransactWriteItems, which needs only PutItem on the table (above).
        { actions: ["dynamodb:Query"], resources: [tableArn] },
        listBucket,
        {
          actions: ["s3:GetObject", "s3:PutObject"],
          resources: [
            $interpolate`${bucketArn}/users/*`,
            $interpolate`${bucketArn}/uploads/*`,
            $interpolate`${bucketArn}/shared/tcgplayer_ids.json`,
            $interpolate`${bucketArn}/shared/build-cache.tar.gz`,
            $interpolate`${bucketArn}/shared/justtcg/*`,
          ],
        },
        // Admin "check now": one light JustTCG call per key for the usage panel.
        { actions: ["secretsmanager:GetSecretValue"], resources: [justtcgSecretArn, ...(justtcgBackupSecretArn ? [justtcgBackupSecretArn] : [])] },
        { actions: ["lambda:InvokeFunction"], resources: [builder.arn] },
        {
          actions: [
            "cognito-idp:ListUsers",
            "cognito-idp:ListUsersInGroup",
            "cognito-idp:AdminGetUser",
            "cognito-idp:AdminListGroupsForUser",
            "cognito-idp:AdminDisableUser",
            "cognito-idp:AdminEnableUser",
            "cognito-idp:AdminUserGlobalSignOut",
          ],
          resources: [userPoolArn],
        },
      ],
    });

    // API Gateway checks the Cognito signature and expiry; the handler then requires an access
    // token from our client, a group, and (for /api/admin/*) the ADMIN group.
    const api = new sst.aws.ApiGatewayV2("Api", {
      transform: {
        stage: (args) => {
          args.defaultRouteSettings = {
            throttlingBurstLimit: 20,
            throttlingRateLimit: 10,
          };
        },
      },
    });
    const auth = api.addAuthorizer({
      name: "cognito",
      jwt: {
        issuer: $interpolate`https://cognito-idp.${region}.amazonaws.com/${userPoolId}`,
        audiences: [clientId],
      },
    });
    api.route("GET /api/health", apiFn.arn);
    api.route("ANY /api/{proxy+}", apiFn.arn, { auth: { jwt: { authorizer: auth.id } } });

    // Nightly "Refresh prices" for every account; EventBridge cron is UTC: 08:00 is 3 AM EST, 4 AM EDT.
    // The builder always refetches JustTCG (--refresh-prices). NIGHTLY_SCHEDULE=off leaves it out.
    const nightly = process.env.NIGHTLY_SCHEDULE ?? "cron(0 8 * * ? *)";
    if (nightly !== "off") {
      new sst.aws.Cron("NightlyRefresh", {
        schedule: nightly as `cron(${string})` | `rate(${string})`,
        function: {
          handler: "hosted/vb_hosted/nightly.handler",
          runtime: "python3.12",
          architecture: "arm64",
          memory: "256 MB",
          timeout: "1 minute",
          copyFiles: scripts,
          environment: { ...shared, BUILDER_FUNCTION: builder.name },
          permissions: [
            tableAccess,
            listBucket,
            { actions: ["lambda:InvokeFunction"], resources: [builder.arn] },
          ],
        },
      });
    }

    // One CloudFront distribution for the site and /api. Authorization has to be in the cache
    // key for CloudFront to pass it on; TTLs stay 0 and the API answers no-store.
    const domain =
      stage === "prod"
        ? {
            name: domainName,
            redirects: [`www.${domainName}`],
            dns: sst.aws.dns({ zone: zoneId }),
          }
        : undefined;
    const router = new sst.aws.Router("Web", {
      domain,
      transform: {
        cachePolicy: (args) => {
          args.defaultTtl = 0;
          args.minTtl = 0;
          args.maxTtl = 31536000;
          args.parametersInCacheKeyAndForwardedToOrigin = {
            cookiesConfig: { cookieBehavior: "none" },
            headersConfig: {
              headerBehavior: "whitelist",
              headers: { items: ["Authorization"] },
            },
            queryStringsConfig: { queryStringBehavior: "all" },
            enableAcceptEncodingBrotli: true,
            enableAcceptEncodingGzip: true,
          };
        },
      },
    });
    router.route("/api", api.url);

    const site = new sst.aws.StaticSite("Site", {
      path: ".",
      build: { command: "node web/build.mjs", output: "web/dist" },
      environment: {
        VB_REGION: region,
        VB_USER_POOL_CLIENT_ID: clientId,
        VB_DATA_BUCKET: bucketName,
      },
      router: { instance: router },
    });

    return { url: router.url, site: site.url, api: api.url };
  },
});
