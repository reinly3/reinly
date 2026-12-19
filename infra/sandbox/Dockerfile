# Sandbox image for the gateway's terminal executor (task 10.2.9).
# The gateway runs it with: no network, read-only root filesystem, no capabilities,
# no-new-privileges, user 65534 (nobody), CPU/memory/process limits, and only the sandbox
# profile's working directory mounted at /work. Add the tools your agents need here.
#   docker build -t reinly/sandbox:latest infra/sandbox
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends ca-certificates git python3 python3-pip make \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /work
USER 65534:65534
