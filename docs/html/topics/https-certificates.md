(SSL Certificate Verification)=

# HTTPS Certificates

```{versionadded} 1.3

```

By default, pip will perform SSL certificate verification for network
connections it makes over HTTPS. These serve to prevent man-in-the-middle
attacks against package downloads.

## Using a specific certificate store

The `--cert` option (and the corresponding `PIP_CERT` environment variable)
allow users to specify a different certificate store/bundle for pip to use. It
is also possible to use `REQUESTS_CA_BUNDLE` or `CURL_CA_BUNDLE` environment
variables.

If you need a specific certificate bundle, you can download the
[Mozilla CA bundle provided by the curl project](https://curl.se/docs/caextract.html).

## Using system certificate stores

```{versionadded} 24.2

```

```{note}
Versions of pip prior to v24.2 did not use system certificates by default.
To use system certificates with pip v22.2 or later, you must opt-in using the `--use-feature=truststore` CLI flag.
```

```{versionchanged} 27.0

```

On platforms supported by the {pypi}`truststore` package, pip now uses only
system certificates by default. It no longer adds the bundled certifi CA
certificates to the system trust store.

If your system has no CA certificates (for example, a minimal Linux container),
install your distribution's CA certificate package, usually named
`ca-certificates`, or configure a CA bundle with `--cert`. A failed certificate
verification does not automatically fall back to certifi.

To temporarily restore the previous behavior (system certificates and certifi),
pass `--use-deprecated=legacy-mixed-certs`. On platforms where truststore is
unavailable, pip warns and retains the bundled certificate behavior.

Pass `--use-feature=truststore-only` to explicitly require system certificate
support. It cannot be combined with either legacy
certificate mode. Explicit CA bundles and trusted hosts remain supported.

If you encounter a TLS/SSL error when using the `truststore` feature you should
open an issue on the [truststore GitHub issue tracker] instead of pip's issue
tracker. The maintainers of truststore will help diagnose and fix the issue.

To opt-out of using system certificates you can pass the `--use-deprecated=legacy-certs`
flag to pip. This uses only the bundled certifi CA certificates. The two
legacy modes cannot be combined.

[truststore github issue tracker]:
  https://github.com/sethmlarson/truststore/issues
