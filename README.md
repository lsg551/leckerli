# Leckerli

Leckerli[^1] is a treat dispenser for pets. It’s powered by a Raspberry Pi Zero
2 W, a camera module, and a small servo motor. The device dispenses treats on
your command while you’re away, and you can watch your pets enjoy them through
the integrated web interface.

## Documentation

To read more about use cases, features or building instructions,
please refer to the [docs](https://lsg551.github.io/Leckerli).

## Compilation

```bash
# dev machine
git clone ...
just build                       # -> dist/leckerli-0.1.0-py3-none-any.whl
scp dist/leckerli-0.1.0-py3-none-any.whl pi@leckerli.local:~/

# On the target (into the venv install.sh created, or any venv):
ssh pi@leckerli.local
/opt/leckerli/bin/pip install --force-reinstall ~/leckerli-0.1.0-py3-none-any.whl
sudo systemctl restart leckerli
```

## License

This project is licensed under the [MIT License](LICENSE).

[^1]: German diminutive for the noun "treat", cf. Wikipedia's page for
[Leckerli](https://de.wikipedia.org/wiki/Leckerli)
