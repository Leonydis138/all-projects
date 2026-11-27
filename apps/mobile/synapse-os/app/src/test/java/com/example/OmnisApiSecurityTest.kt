package com.example

import org.junit.Assert.assertFalse
import org.junit.Test

class OmnisApiSecurityTest {
    @Test
    fun `tenant API client does not follow redirects`() {
        val client = buildOmnisHttpClient()

        assertFalse("HTTP redirects must not replay tenant bearer credentials", client.followRedirects)
        assertFalse("HTTPS downgrade redirects must not be followed", client.followSslRedirects)
    }
}
