.PHONY: sync test build deploy dashboard watchlist
PYTHON ?= python

sync:
	cmp models/ml_logreg_v2.json aws/src/models/ml_logreg_v2.json
	cmp models/ml_gbt.json aws/src/models/ml_gbt.json
	cp strategies.py aws/src/strategies.py

test: sync
	$(PYTHON) -m unittest discover -s tests -v
	npm test --prefix dashboard

build: test
	cd aws && sam build

deploy: build
	cd aws && sam deploy --guided

dashboard:
	bash aws/scripts/deploy_dashboard.sh

watchlist:
	bash aws/scripts/set_watchlist.sh
