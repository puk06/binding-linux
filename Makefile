.PHONY: layer test install-layer clean

layer:
	cmake -S layer -B layer/build -DCMAKE_BUILD_TYPE=Release
	cmake --build layer/build -j

test:
	python3 -m unittest discover -s tests -v

install-layer: layer
	./binding-linux install-layer --force

clean:
	rm -rf layer/build
