default:
    @just --list

init:
    git submodule update --init --recursive

build:
    python3 bench/cli.py build

deploy: build
    ansible-playbook -i {{quote(env("ANSIBLE_INVENTORY", "build/inventory.json"))}} infra/ansible/deploy.yml

[positional-arguments]
bench *ARGS:
    @python3 bench/cli.py "$@"

test:
    python3 -m unittest discover -s bench/tests
