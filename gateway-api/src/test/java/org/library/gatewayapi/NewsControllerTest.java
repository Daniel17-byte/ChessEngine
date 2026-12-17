package org.library.gatewayapi;

import org.junit.jupiter.api.Test;
import java.nio.charset.StandardCharsets;
import static org.junit.jupiter.api.Assertions.*;

class NewsControllerTest {
    @Test void filtersAndDeduplicates() throws Exception {
        String item = "<item><title><![CDATA[Rapid &amp; Blitz]]></title><link>https://www.fide.com/game/</link>"
                + "<pubDate>Tue, 15 Dec 2026 12:14:55 +0000</pubDate></item>";
        String xml = "<rss><channel>" + item + item + item.replace("fide.com", "example.org")
                + item.replace("https:", "http:") + item.replace("2026", "invalid") + "</channel></rss>";
        var rows = NewsController.parse(NewsController.Source.FIDE, xml.getBytes(StandardCharsets.UTF_8));
        assertEquals(1, rows.size());
        assertEquals("Rapid & Blitz", rows.getFirst().title());
        assertEquals("2026-12-15T12:14:55Z", rows.getFirst().published().toString());
        assertTrue(NewsController.parse(NewsController.Source.ECU, new byte[1_048_577]).isEmpty());
    }

    @Test void publicFeedsWhenRequested() {
        org.junit.jupiter.api.Assumptions.assumeTrue(Boolean.getBoolean("news.live"));
        var controller = new NewsController();
        var feed = controller.news();
        assertTrue(feed.unavailable().isEmpty(), feed.unavailable().toString());
        assertTrue(feed.articles().size() >= 3);
        assertSame(feed, controller.news());
    }
}
