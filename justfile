default:
    @just --list

inventory := env("ANSIBLE_INVENTORY", "build/inventory.json")
prefix := env("AZURE_NAME_PREFIX", "rdma")
admin := env("AZURE_ADMIN_USER", "azureuser")
ssh_key := env("AZURE_SSH_KEY", home_directory() / ".ssh/id_ed25519")
server_size := env("AZURE_VM_SIZE", "Standard_F1als_v7")

init:
    git submodule update --init --recursive

# Serve the presentation locally, caching reveal.js on first use.
deck port="8000":
    python3 infra/prepare_deck.py
    @echo {{quote("Open http://127.0.0.1:" + port + "/ (Ctrl+C to stop)")}}
    python3 -m http.server --bind 127.0.0.1 --directory build/deck {{quote(port)}}

azure-group:
    az group create --name {{quote(env("AZURE_RESOURCE_GROUP"))}} --location {{quote(env("AZURE_LOCATION"))}} -o none

azure-validate: (_azure "validate")

azure-deploy: (_azure "create") inventory-refresh

_azure action:
    #!/usr/bin/env bash
    set -euo pipefail
    public_key="$(cat {{quote(ssh_key + ".pub")}})"
    az deployment group {{action}} --resource-group {{quote(env("AZURE_RESOURCE_GROUP"))}} \
        --name net-bench --template-file infra/azure/main.bicep \
        --parameters location={{quote(env("AZURE_LOCATION"))}} namePrefix={{quote(prefix)}} \
          adminUsername={{quote(admin)}} adminPublicKey="$public_key" sshSource={{quote(env("AZURE_SSH_SOURCE"))}} \
          serverSize={{quote(server_size)}} clientSize={{quote(env("AZURE_CLIENT_SIZE", server_size))}} \
        --query properties.provisioningState -o tsv

inventory-refresh:
    @python3 infra/azure/inventory.py --group {{quote(env("AZURE_RESOURCE_GROUP"))}} \
        --prefix {{quote(prefix)}} --user {{quote(admin)}} --key {{quote(ssh_key)}}

prepare-rdma:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/prepare_rdma.yml

rping-test:
    ANSIBLE_HOST_PATTERN_MISMATCH=error ansible-playbook -i {{quote(inventory)}} infra/ansible/rping.yml

build:
    python3 bench/cli.py build

deploy: build
    ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml

deploy-mana-fix:
    python3 infra/build_mana.py
    ansible-playbook -i {{quote(inventory)}} infra/ansible/deploy.yml --tags mana-fix

[positional-arguments]
bench *ARGS:
    @python3 bench/cli.py "$@"

test:
    python3 -m unittest discover -s bench/tests
