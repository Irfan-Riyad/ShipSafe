# Running ShipSafe on AWS (ECR + EKS)

This is optional. Local kind is enough for the project. On AWS:

- **ECR** stores the `shortener` and `shipsafe-operator` images.
- **EKS** runs the same Helm chart, Envoy Gateway, Prometheus, Grafana and Loki.
- **GitHub Actions** signs in to AWS with OIDC (no stored access keys), pushes images to ECR,
  and creates a `SafeRelease` on EKS for every push to `main`.

> **Cost warning.** EKS bills every hour the cluster exists: the control plane, two `t3.large`
> nodes and a load balancer. That is roughly USD 0.30 an hour, about USD 7 a day, at
> us-east-1 prices. Do step 8 (clean up) as soon as you are done.

## 0. What you need

- An AWS account and the [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html),
  signed in (`aws sts get-caller-identity` works)
- [eksctl](https://eksctl.io/installation/), kubectl, Helm, Docker, make

Set these once per terminal. Change the region and the GitHub repo to yours:

```bash
export AWS_REGION=us-east-1
export ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
export ECR=$ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com
export GH_REPO=<your-github-user>/shipsafe
```

If you change the region, change `metadata.region` in `deploy/eks-cluster.yaml` too.

## 1. Create the ECR repositories and push the first images

```bash
for repo in shortener shipsafe-operator; do
  aws ecr create-repository --repository-name "$repo" --region "$AWS_REGION" \
    --image-scanning-configuration scanOnPush=true
done

aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$ECR"
docker build -t "$ECR/shortener:v1" app
docker build -t "$ECR/shipsafe-operator:v1" operator
docker push "$ECR/shortener:v1"
docker push "$ECR/shipsafe-operator:v1"
```

## 2. Create the EKS cluster

```bash
eksctl create cluster -f deploy/eks-cluster.yaml    # about 15-20 minutes
kubectl get nodes                                   # 2 nodes, Ready
```

eksctl points kubectl at the new cluster. Every `make` target below works with the current
kubectl context. Do **not** run `make cluster`, which creates a kind cluster.

## 3. Install the stack

```bash
make gateway monitoring logging

helm upgrade --install shipsafe helm/shipsafe --wait --timeout 5m \
  --set app.image.repository="$ECR/shortener" --set app.image.tag=v1 \
  --set operator.image.repository="$ECR/shipsafe-operator" --set operator.image.tag=v1
```

The EKS nodes can pull from ECR in the same account without extra setup: eksctl gives the
node group's role read access to ECR.

## 4. Reach the app

On EKS, Envoy Gateway gets an AWS load balancer, so you do not need `make forward`:

```bash
kubectl get svc -n envoy-gateway-system \
  -l gateway.envoyproxy.io/owning-gateway-name=shipsafe-gw \
  -o jsonpath='{.items[0].status.loadBalancer.ingress[0].hostname}'; echo
# wait a minute or two for DNS, then:
python3 scripts/loadgen.py --url http://<that-hostname>
```

Grafana and Prometheus stay private. Open them with `make grafana` and `make prometheus` as on kind.

## 5. Let GitHub Actions sign in to AWS (OIDC)

Create the GitHub identity provider once per AWS account. Skip this command if it already exists:

```bash
aws iam create-open-id-connect-provider \
  --url https://token.actions.githubusercontent.com \
  --client-id-list sts.amazonaws.com
```

Create a role that only workflow runs from your repository's `main` branch and its `production`
environment can assume. The release job uses that environment, which changes the token's subject:

```bash
cat > trust.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::${ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com"},
      "StringLike": {"token.actions.githubusercontent.com:sub": [
        "repo:${GH_REPO}:ref:refs/heads/main",
        "repo:${GH_REPO}:environment:production"
      ]}
    }
  }]
}
EOF

cat > permissions.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
    {"Effect": "Allow",
     "Action": ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer",
                "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage"],
     "Resource": ["arn:aws:ecr:${AWS_REGION}:${ACCOUNT}:repository/shortener",
                  "arn:aws:ecr:${AWS_REGION}:${ACCOUNT}:repository/shipsafe-operator"]},
    {"Effect": "Allow", "Action": "eks:DescribeCluster",
     "Resource": "arn:aws:eks:${AWS_REGION}:${ACCOUNT}:cluster/shipsafe"}
  ]
}
EOF

aws iam create-role --role-name shipsafe-github --assume-role-policy-document file://trust.json
aws iam put-role-policy --role-name shipsafe-github --policy-name shipsafe-ci \
  --policy-document file://permissions.json
export ROLE_ARN=arn:aws:iam::${ACCOUNT}:role/shipsafe-github
```

Let that role create SafeReleases in the cluster, and nothing else. The Helm chart already binds
the Kubernetes group `shipsafe-releasers` to a Role that can only manage SafeReleases
(`helm/shipsafe/templates/release-rbac.yaml`). Map the IAM role to that group:

```bash
aws eks create-access-entry --cluster-name shipsafe --region "$AWS_REGION" \
  --principal-arn "$ROLE_ARN" --kubernetes-groups shipsafe-releasers
```

## 6. Turn on the AWS jobs in GitHub

In the repository, open **Settings → Secrets and variables → Actions → Variables** and add:

| Variable | Value |
|---|---|
| `AWS_REGION` | your region, e.g. `us-east-1` |
| `AWS_ROLE_ARN` | the `$ROLE_ARN` from step 5 |
| `EKS_CLUSTER` | `shipsafe` |
| `SHIPSAFE_MIN_REQUESTS` | optional: `0` if nothing sends traffic to the EKS app |

None of these are secrets: the role can only be assumed by your repository's workflows.
Optional: in **Settings → Environments → production**, add yourself as a required reviewer, so each
release to EKS waits for your approval.

## 7. Ship a change

Push to `main`. The workflow then:

1. runs the tests and the kind end-to-end test,
2. pushes `shortener:<commit sha>` and `shipsafe-operator:<commit sha>` to ECR (and GHCR),
3. runs `scripts/release.sh <short sha> $ECR/shortener:<sha>` against EKS. This creates a
   `SafeRelease` and waits. The job passes if the release is `Promoted` and fails if it is
   `RolledBack`, with the reason in the log.

Each traffic step needs real traffic to be judged. Keep `scripts/loadgen.py` running against
the load balancer during the release, or set `SHIPSAFE_MIN_REQUESTS` to `0`.

Watch it from your machine with `kubectl get sr -w`.

## 8. Clean up

```bash
eksctl delete cluster -f deploy/eks-cluster.yaml
for repo in shortener shipsafe-operator; do
  aws ecr delete-repository --repository-name "$repo" --region "$AWS_REGION" --force
done
aws iam delete-role-policy --role-name shipsafe-github --policy-name shipsafe-ci
aws iam delete-role --role-name shipsafe-github
```

Remove the `EKS_CLUSTER` variable in GitHub too. Otherwise the release job tries to reach a
cluster that no longer exists.
