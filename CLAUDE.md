Always make sure to refer to @AGENTS.md for guidance, best practices, and instructions.

## AWS
- Claude Code and other agents use the read-only profile `dev-ro` only.
- Anything that creates, changes or deletes AWS resources (including `terraform apply` and
  `cdk deploy`) is run by a human.
