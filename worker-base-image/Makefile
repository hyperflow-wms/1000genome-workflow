REPO_NAME = 1000genome-worker-base
PREFIX = hyperflowwms
VERSION = 1.9
TAG = $(VERSION)
# The git object ids of the committed Dockerfile and scripts/, joined by '-'.
# The image carries them in a label, which CI compares with its checkout.
SOURCE = $(shell git rev-parse HEAD:./Dockerfile HEAD:./scripts | paste -sd- -)

all: push

image:
	docker build --no-cache --label io.github.hyperflow-wms.worker-base.source=$(SOURCE) -t $(PREFIX)/$(REPO_NAME):$(TAG) .
	docker tag $(PREFIX)/$(REPO_NAME):$(TAG) $(PREFIX)/$(REPO_NAME):latest

# The version tag goes last, so a published version tag means both were pushed.
push: image
	docker push $(PREFIX)/$(REPO_NAME):latest
	docker push $(PREFIX)/$(REPO_NAME):$(TAG)

clean:
	docker rmi $(PREFIX)/$(REPO_NAME):$(TAG) $(PREFIX)/$(REPO_NAME):latest || true

.PHONY: all image push clean
