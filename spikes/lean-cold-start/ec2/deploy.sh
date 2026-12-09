#!/usr/bin/env bash
# Deploy the EC2 variant.  Run ../deploy.sh first: the instance copies Lean
# from the image it pushes.  The instance accepts no inbound connections.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-my-profile}"
export AWS_REGION="${AWS_REGION:-eu-west-1}"
STACK=manicule-lean-spike

REPO=$(aws cloudformation describe-stacks --stack-name "$STACK-repo" \
  --query "Stacks[0].Outputs[?OutputKey=='RepositoryUri'].OutputValue" --output text)
DIGEST=$(aws ecr describe-images --repository-name manicule-lean-spike --image-ids imageTag=spike \
  --query 'imageDetails[0].imageDigest' --output text)

aws cloudformation deploy --stack-name "$STACK-ec2" --template-file ec2.yaml \
  --capabilities CAPABILITY_IAM --tags project=manicule-cloud \
  --parameter-overrides "ImageUri=$REPO@$DIGEST"
