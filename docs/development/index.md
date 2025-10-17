# Development

This page provides a brief introduction of how the application works and is
deployed onto the edge device.

The application is really simple. The heavy lifting is done by [MediaMTX](https://github.com/bluenviron/mediamtx),
which works out of the box with many Raspberry Pi camera modules. Once its
binary is installed along its configuration file, a WebRTC stream is open
and ready to be consumed at http://<Raspberry-Pi>:8889/cam by any WebRTC-compatible
client (e.g., all modern browsers).

This stream is then embedded into the tiny HTML landing page (cf. [`index.html`]):

```html
<iframe src="http://<Raspberry-Pi>:8889/cam" scrolling="no"></iframe>
```

But it can also be further customised. MediaMTX provides their [WebRTC read page (HTML)](https://mediamtx.org/docs/usage/internal/servers/webrtc/read_index.html)
and [reader.js](https://mediamtx.org/docs/usage/internal/servers/webrtc/reader.js)
that are sent along when accessing http://<Raspberry-Pi>:8889/cam.


