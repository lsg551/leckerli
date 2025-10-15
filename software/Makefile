PI_ZERO_2W=aarch64-unknown-linux-gnu

help:	## Show this help and exit.
	@egrep -h '\s##\s' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m  %-30s\033[0m %s\n", $$1, $$2}'

leckerli: 	## Build the leckerli binary for the target architecture
	cross build --target ${PI_ZERO_2W} --release

ship: leckerli	## Copy the leckerli binary to the target via SSH
	scp target/${PI_ZERO_2W}/release/leckerli leckerli:~/
