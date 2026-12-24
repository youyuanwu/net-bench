default:
    @just --list

inventory := env("ANSIBLE_INVENTORY", "build/inventory.json")
admin := env("AZURE_ADMIN_USER", "azureuser")
ssh_key := env("AZURE_SSH_KEY", home_directory() / ".ssh/id_ed25519")

init:
    git submodule update --init --recursive

# Serve the presentation locally, caching reveal.js on first use.
deck port="8000":
    python3 infra/prepare_deck.py
    @echo {{quote("Open http://127.0.0.1:" + port + "/ (Ctrl+C to stop)")}}
    python3 -m http.server --bind 127.0.0.1 --directory build/deck {{quote(port)}}

azure-group:
    az group create --name {{quote(env("AZURE_RESOURCE_GROUP"))}} --location {{quote(env("AZURE_LOCATION"))}} -o none

azure-validate profile="rdma": (_azure "validate" profile)

azure-deploy profile="rdma": (_azure "create" profile) (inventory-refresh profile)

_azure action profile:
    #!/usr/bin/env bash
    set -euo pipefail
    profile={{quote(profile)}}
    case "$profile" in
      rdma) server_size="${AZURE_VM_SIZE:-Standard_F1als_v7}" ;;
      dpdk|combined) server_size="${AZURE_VM_SIZE:?Set AZURE_VM_SIZE to a size supporting two accelerated NICs}" ;;
      *) echo "Expected rdma, dpdk or combined" >&2; exit 1 ;;
    esac
    public_key="$(cat {{quote(ssh_key + ".pub")}})"
    az deployment group {{action}} --resource-group {{quote(env("AZURE_RESOURCE_GROUP"))}} \
        --name net-bench --template-file infra/azure/main.bicep \
        --parameters location={{quote(env("AZURE_LOCATION"))}} namePrefix={{quote(env("AZURE_NAME_PREFIX", profile))}} profile="$profile" \
          adminUsername={{quote(admin)}} adminPublicKey="$public_key" sshSource={{quote(env("AZURE_SSH_SOURCE"))}} \
          serverSize="$server_size" clientSize="${AZURE_CLIENT_SIZE:-$server_size}" \
        --query properties.provisioningState -o tsv

inventory-refresh profile="rdma":
    @python3 infra/azure/inventory.py --group {{quote(env("AZURE_RESOURCE_GROUP"))}} \
        --profile {{quote(profile)}} --prefix {{quote(env("AZURE_NAME_PREFIX", profile))}} \
        --user {{quote(admin)}} --key {{quote(ssh_key)}}

prepare-dpdk:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/prepare_dpdk.yml

prepare-dpdk-both:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/prepare_dpdk.yml -e dpdk_client=true

prepare-rdma:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/prepare_rdma.yml

rping-test:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/rping.yml

build:
    python3 bench/cli.py build

build-dpdk:
    cargo build --locked --release --target-dir build/target -p dpdk-net-bench

build-xdp:
    cargo build --locked --release --target-dir build/target -p xdp-net-bench

deploy-xdp: build-xdp
    cargo build --locked --release --target-dir build/target -p rdma-io-bench
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml -e deploy_xdp=true

test-dpdk:
    cargo test --locked --release -p dpdk-net-bench

deploy: build
    ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml

deploy-dpdk: (_deploy-dpdk "false")

deploy-dpdk-both: (_deploy-dpdk "true")

_deploy-dpdk client: build-dpdk
    cargo build --locked --release --target-dir build/target -p rdma-io-bench
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml -e deploy_dpdk=true -e dpdk_client={{quote(client)}}

deploy-mana-fix:
    python3 infra/build_mana.py
    ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml --tags mana-fix

[positional-arguments]
bench *ARGS:
    @python3 bench/cli.py "$@"

test:
    python3 -m unittest discover -s bench/tests
