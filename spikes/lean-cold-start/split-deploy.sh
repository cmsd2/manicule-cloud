#!/usr/bin/env bash
# Build the split image and the private files from the main image, push the
# image, deploy the split stack, and upload the private files to its bucket.
# Run deploy.sh first: this uses its image and repository.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-my-profile}"
export AWS_REGION="${AWS_REGION:-eu-west-1}"
STACK=manicule-lean-spike

docker build --platform linux/arm64 --provenance=false -f Dockerfile.split --target moved -t manicule-lean-spike:moved .
docker build --platform linux/arm64 --provenance=false -f Dockerfile.split -t manicule-lean-spike:split .
rm -rf build/private && mkdir -p build
cid=$(docker create manicule-lean-spike:moved)
docker cp "$cid:/private" build/private
docker rm "$cid" > /dev/null

REPO=$(aws cloudformation describe-stacks --stack-name "$STACK-repo" \
  --query "Stacks[0].Outputs[?OutputKey=='RepositoryUri'].OutputValue" --output text)
aws ecr get-login-password | docker login --username AWS --password-stdin "${REPO%%/*}"
docker tag manicule-lean-spike:split "$REPO:split"
time docker push "$REPO:split"
DIGEST=$(aws ecr describe-images --repository-name manicule-lean-spike --image-ids imageTag=split \
  --query 'imageDetails[0].imageDigest' --output text)

aws cloudformation deploy --stack-name "$STACK-split" --template-file split.yaml \
  --capabilities CAPABILITY_IAM --tags project=manicule-cloud \
  --parameter-overrides "ImageUri=$REPO@$DIGEST"
BUCKET=$(aws cloudformation describe-stacks --stack-name "$STACK-split" \
  --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text)
time aws s3 sync build/private/opt "s3://$BUCKET/opt" --only-show-errors
echo "Uploaded $(find build/private -type f | wc -l) files to $BUCKET"
