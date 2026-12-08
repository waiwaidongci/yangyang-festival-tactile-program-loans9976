.PHONY: test demo correction-demo run
test:
	python3 -m unittest
demo:
	python3 -m service demo
correction-demo:
	python3 -m service --db state/correction-demo.sqlite3 demo --scenario fixtures/catalog-correction.json
run:
	python3 -m service serve
