default:
    @just --list

init:
    git submodule update --init --recursive

build:
    python3 bench/cli.py build

deploy: build
    ansible-playbook -i {{quote(env("ANSIBLE_INVENTORY", "build/inventory.json"))}} infra/ansible/deploy.yml

deploy-mana-fix:
    python3 infra/build_mana.py
    ansible-playbook -i {{quote(env("ANSIBLE_INVENTORY", "build/inventory.json"))}} infra/ansible/deploy.yml --tags mana-fix

[positional-arguments]
bench *ARGS:
    @python3 bench/cli.py "$@"

test:
    python3 -m unittest discover -s bench/tests
