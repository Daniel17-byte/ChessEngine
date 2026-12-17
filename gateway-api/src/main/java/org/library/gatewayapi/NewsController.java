package org.library.gatewayapi;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.util.HtmlUtils;
import org.w3c.dom.Element;
import javax.xml.parsers.DocumentBuilderFactory;
import java.io.ByteArrayInputStream;
import java.net.URI;
import java.net.http.*;
import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.*;

@RestController
public class NewsController {
    enum Source {
        FIDE("FIDE", "www.fide.com"),
        ECU("European Chess Union", "www.europechess.org");

        final String label, host;
        Source(String label, String host) {
            this.label = label;
            this.host = host;
        }
    }

    public record Article(String title, String url, String source, Instant published) {}
    public record Feed(List<Article> articles, List<String> unavailable) {}

    private final HttpClient client = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(3)).build();
    private final Map<Source, List<Article>> cache = new EnumMap<>(Source.class);
    private Instant nextRefresh = Instant.MIN;
    private Feed latest = new Feed(List.of(), List.of());

    @GetMapping("/api/news")
    public synchronized Feed news() {
        if (Instant.now().isBefore(nextRefresh)) return latest;
        var pending = new EnumMap<Source, CompletableFuture<List<Article>>>(Source.class);
        for (Source source : Source.values()) {
            var request = HttpRequest.newBuilder(URI.create("https://" + source.host + "/feed/"))
                    .timeout(Duration.ofSeconds(6)).header("User-Agent", "ChessEngine/1.0 RSS reader").build();
            pending.put(source, client.sendAsync(request, HttpResponse.BodyHandlers.ofInputStream())
                    .thenApplyAsync(response -> {
                        try (var body = response.body()) {
                            if (response.statusCode() != 200) return List.<Article>of();
                            return parse(source, body.readNBytes(1_048_577));
                        } catch (Exception ex) {
                            return List.<Article>of();
                        }
                    }).completeOnTimeout(List.of(), 7, TimeUnit.SECONDS).exceptionally(ex -> List.of()));
        }
        var unavailable = new ArrayList<String>();
        pending.forEach((source, future) -> {
            var articles = future.join();
            if (articles.isEmpty()) unavailable.add(source.label);
            else cache.put(source, articles);
        });
        var merged = cache.values().stream().flatMap(Collection::stream)
                .sorted(Comparator.comparing(Article::published).reversed()).toList();
        latest = new Feed(merged, List.copyOf(unavailable));
        nextRefresh = Instant.now().plusSeconds(unavailable.isEmpty() ? 900 : 120);
        return latest;
    }

    private static String field(Element item, String name) {
        var node = item.getElementsByTagName(name).item(0);
        return node == null ? "" : node.getTextContent().strip();
    }

    static List<Article> parse(Source source, byte[] xml) throws Exception {
        if (xml.length > 1_048_576) return List.of();
        var factory = DocumentBuilderFactory.newInstance();
        factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        factory.setAttribute(javax.xml.XMLConstants.ACCESS_EXTERNAL_DTD, "");
        factory.setAttribute(javax.xml.XMLConstants.ACCESS_EXTERNAL_SCHEMA, "");
        var doc = factory.newDocumentBuilder().parse(new ByteArrayInputStream(xml));
        var items = doc.getElementsByTagName("item");
        var unique = new LinkedHashMap<String, Article>();
        for (int i = 0; i < items.getLength() && unique.size() < 30; i++) {
            var item = (Element) items.item(i);
            try {
                var link = URI.create(field(item, "link"));
                var title = HtmlUtils.htmlUnescape(field(item, "title"));
                if (!"https".equals(link.getScheme()) || !source.host.equalsIgnoreCase(link.getHost())
                        || link.getUserInfo() != null || link.getPort() != -1 || title.isBlank()
                        || title.length() > 350 || link.toString().length() > 2048) continue;
                var date = ZonedDateTime.parse(field(item, "pubDate"), DateTimeFormatter.RFC_1123_DATE_TIME);
                unique.putIfAbsent(link.toString(), new Article(title, link.toString(), source.label, date.toInstant()));
            } catch (IllegalArgumentException | DateTimeException ignored) {
                // A malformed item should not hide the rest of the publication.
            }
        }
        return List.copyOf(unique.values());
    }
}
