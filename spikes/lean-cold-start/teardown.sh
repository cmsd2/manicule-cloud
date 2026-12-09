#!/usr/bin/env bash
# Delete the spike: the split stack (emptying its versioned bucket first),
# the EC2 stack, the functions, then the image repository and its images.
set -euo pipefail
cd "$(dirname "$0")"
export AWS_PROFILE="${AWS_PROFILE:-my-profile}"
export AWS_REGION="${AWS_REGION:-eu-west-1}"
STACK=manicule-lean-spike

if aws cloudformation describe-stacks --stack-name "$STACK-split" > /dev/null 2>&1; then
  BUCKET=$(aws cloudformation describe-stacks --stack-name "$STACK-split" \
    --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text)
  if [ -n "$BUCKET" ] && [ "$BUCKET" != "None" ]; then
    uv run --quiet --with boto3 python - "$BUCKET" <<'PY'
import sys, boto3
boto3.resource("s3").Bucket(sys.argv[1]).object_versions.delete()
print("Emptied", sys.argv[1])
PY
  fi
  aws cloudformation delete-stack --stack-name "$STACK-split"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK-split"
fi
if aws cloudformation describe-stacks --stack-name "$STACK-ec2" > /dev/null 2>&1; then
  RESULTS=$(aws cloudformation describe-stacks --stack-name "$STACK-ec2" \
    --query "Stacks[0].Outputs[?OutputKey=='ResultsBucket'].OutputValue" --output text)
  if [ -n "$RESULTS" ] && [ "$RESULTS" != "None" ]; then aws s3 rm "s3://$RESULTS" --recursive; fi
fi
aws cloudformation delete-stack --stack-name "$STACK-ec2"
aws cloudformation wait stack-delete-complete --stack-name "$STACK-ec2"
for s in "$STACK" "$STACK-repo"; do
  aws cloudformation delete-stack --stack-name "$s"
  aws cloudformation wait stack-delete-complete --stack-name "$s"
done
echo "Deleted $STACK-split, $STACK-ec2, $STACK and $STACK-repo"
