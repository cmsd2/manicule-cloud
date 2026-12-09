#!/usr/bin/env bash
# Push the image built by `docker build` and deploy the spike's functions.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-my-profile}"
export AWS_REGION="${AWS_REGION:-eu-west-1}"
STACK=manicule-lean-spike

aws cloudformation deploy --stack-name "$STACK-repo" --template-file repo.yaml \
  --tags project=manicule-cloud
REPO=$(aws cloudformation describe-stacks --stack-name "$STACK-repo" \
  --query "Stacks[0].Outputs[?OutputKey=='RepositoryUri'].OutputValue" --output text)

aws ecr get-login-password | docker login --username AWS --password-stdin "${REPO%%/*}"
docker tag manicule-lean-spike:local "$REPO:spike"
time docker push "$REPO:spike"
DIGEST=$(aws ecr describe-images --repository-name manicule-lean-spike --image-ids imageTag=spike \
  --query 'imageDetails[0].imageDigest' --output text)

aws cloudformation deploy --stack-name "$STACK" --template-file template.yaml \
  --capabilities CAPABILITY_IAM --tags project=manicule-cloud \
  --parameter-overrides "ImageUri=$REPO@$DIGEST"
