# PI_ZERO_2W=armv7-unknown-linux-gnueabihf
PI_ZERO_2W=armv7-unknown-linux-musleabihf

help:	## Show this help and exit.
	@egrep -h '\s##\s' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m  %-30s\033[0m %s\n", $$1, $$2}'

leckerli: 	## Build the leckerli binary for the Raspberry Pi Zero 2 W
	rustup target add ${PI_ZERO_2W}
	cargo build --target ${PI_ZERO_2W} --release
# 	rsync target/${PI_ZERO_2W}/release/leckerli leckerli:/usr/local/bin/leckerli
	scp target/${PI_ZERO_2W}/release/leckerli leckerli:~/
