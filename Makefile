# Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>
.PHONY: list install test build
list:    ; @scripts/projects.sh list
install: ; @scripts/projects.sh install $(P)
test:    ; @scripts/projects.sh test $(P)
build:   ; @scripts/projects.sh build $(P)
# Example: make test P=services/covenant

probe:   ; @python3 scripts/omnis_live_probe.py
