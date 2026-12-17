package com.dudusync.swvrcamera

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PairUrlTest {
    @Test
    fun httpsCamViraWssWs() {
        val t = PairUrl.parse("https://192.168.0.10:8443/cam?t=abc_123")
        assertEquals("wss://192.168.0.10:8443/ws?t=abc_123", t?.wsUrl)
        assertEquals("192.168.0.10:8443", t?.displayHost)
        assertEquals("192.168.0.10", t?.host)
        assertEquals("abc_123", t?.token)
    }

    @Test
    fun wsProntoPassaDireto() {
        val t = PairUrl.parse("wss://10.0.0.5:9000/ws?t=tok")
        assertEquals("wss://10.0.0.5:9000/ws?t=tok", t?.wsUrl)
    }

    @Test
    fun httpViraWsEPortaPadrao() {
        val t = PairUrl.parse("http://192.168.1.2/cam?t=x")
        assertEquals("ws://192.168.1.2:80/ws?t=x", t?.wsUrl)
    }

    @Test
    fun invalidasRetornamNull() {
        assertNull(PairUrl.parse(""))
        assertNull(PairUrl.parse("https://192.168.0.10:8443/cam"))
        assertNull(PairUrl.parse("https://192.168.0.10:8443/outra?t=abc"))
        assertNull(PairUrl.parse("texto qualquer"))
    }
}
