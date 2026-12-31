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

azure-validate profile="rdma" topology="auto": (_azure "validate" profile topology)

azure-deploy profile="rdma" topology="auto": (_azure "create" profile topology) (inventory-refresh profile)

_azure action profile topology:
    #!/usr/bin/env bash
    set -euo pipefail
    profile={{quote(profile)}}
    case "$profile" in
      rdma) server_size="${AZURE_VM_SIZE:-Standard_F1als_v7}" ;;
      dpdk|combined) server_size="${AZURE_VM_SIZE:?Set AZURE_VM_SIZE to a size supporting two accelerated NICs}" ;;
      *) echo "Expected rdma, dpdk or combined" >&2; exit 1 ;;
    esac
    server_zone="${AZURE_SERVER_ZONE:-}"
    client_zone="${AZURE_CLIENT_ZONE:-}"
    case {{quote(topology)}} in
      auto) ;;
      regional)
        if [[ -n "$server_zone$client_zone" ]]; then
          echo "Unset both zones for regional placement" >&2; exit 1
        fi ;;
      same-zone)
        server_zone="${server_zone:-${client_zone:-1}}"
        client_zone="${client_zone:-$server_zone}"
        if [[ "$server_zone" != "$client_zone" ]]; then
          echo "Expected matching zones for same-zone placement" >&2; exit 1
        fi ;;
      cross-zone)
        server_zone="${server_zone:-1}"
        client_zone="${client_zone:-2}"
        if [[ "$server_zone" == "$client_zone" ]]; then
          echo "Expected distinct zones for cross-zone placement" >&2; exit 1
        fi ;;
      *) echo "Expected auto, regional, same-zone or cross-zone" >&2; exit 1 ;;
    esac
    use_ppg="${AZURE_PPG:-false}"
    case "$use_ppg" in
      true|false) ;;
      *) echo "Expected AZURE_PPG=true or false" >&2; exit 1 ;;
    esac
    if [[ -n "$server_zone$client_zone" ]]; then
      if [[ -z "$server_zone" || -z "$client_zone" || "$server_zone" == "$client_zone" ]]; then
        use_ppg=true
      elif [[ "$use_ppg" == true ]]; then
        echo "AZURE_PPG=true cannot span availability zones" >&2; exit 1
      fi
    fi
    public_key="$(cat {{quote(ssh_key + ".pub")}})"
    az deployment group {{action}} --resource-group {{quote(env("AZURE_RESOURCE_GROUP"))}} \
        --name net-bench --template-file infra/azure/main.bicep \
        --parameters location={{quote(env("AZURE_LOCATION"))}} namePrefix={{quote(env("AZURE_NAME_PREFIX", profile))}} profile="$profile" \
          adminUsername={{quote(admin)}} adminPublicKey="$public_key" sshSource={{quote(env("AZURE_SSH_SOURCE"))}} \
          serverSize="$server_size" clientSize="${AZURE_CLIENT_SIZE:-$server_size}" \
          serverZone="$server_zone" clientZone="$client_zone" usePpg="$use_ppg" \
        --query properties.provisioningState -o tsv

inventory-refresh profile="rdma":
    @python3 infra/azure/inventory.py --group {{quote(env("AZURE_RESOURCE_GROUP"))}} \
        --profile {{quote(profile)}} --prefix {{quote(env("AZURE_NAME_PREFIX", profile))}} \
        --user {{quote(admin)}} --key {{quote(ssh_key)}}

prepare-dpdk:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/prepare_dpdk.yml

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
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml

deploy-dpdk: build-dpdk
    cargo build --locked --release --target-dir build/target -p rdma-io-bench
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml -e deploy_dpdk=true

[positional-arguments]
bench *ARGS:
    @python3 bench/cli.py "$@"

test:
    python3 -m unittest discover -s bench/tests
