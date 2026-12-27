package dev.lenscheck.java;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class RoutesTest {
    @TempDir
    Path repo;

    private static final String CHAIN = """
        package app.config;
        import org.springframework.http.HttpMethod;
        import org.springframework.security.web.SecurityFilterChain;
        class SecurityConfiguration {
            SecurityFilterChain filterChain(HttpSecurity http) {
                http.authorizeHttpRequests(authz -> authz
                    .requestMatchers(HttpMethod.POST, "/api/authenticate").permitAll()
                    .requestMatchers("/api/register").permitAll()
                    .requestMatchers("/api/admin/**").hasAuthority("ROLE_ADMIN")
                    .requestMatchers(someMatcher()).permitAll()
                    .requestMatchers("/api/**").authenticated());
                return http.build();
            }
        }
        """;

    private static final String CONTROLLER = """
        package app.web;
        import org.springframework.web.bind.annotation.*;
        import org.springframework.security.access.prepost.PreAuthorize;
        @RestController
        @RequestMapping("/api")
        class Api {
            static final String USERS = "/users";
            @PostMapping("/authenticate") void login() {}
            @GetMapping("/authenticate") void whoAmI() {}
            @PostMapping("/register") void register() {}
            @PreAuthorize("permitAll()") @GetMapping("/open-by-annotation") void annotated() {}
            @PreAuthorize("hasAuthority(\\"" + "ROLE_ADMIN" + "\\")") @PostMapping("/register-admin") void admin() {}
            @GetMapping(USERS) void users() {}
            @RequestMapping(value = "/any") void any() {}
        }
        """;

    private Map<String, JsonObject> roots(String... files) throws Exception {
        for (int i = 0; i < files.length; i += 2) {
            Path p = repo.resolve(files[i]);
            Files.createDirectories(p.getParent());
            Files.writeString(p, files[i + 1]);
        }
        JsonArray arr = Routes.roots(Index.build(repo), new JsonObject()).getAsJsonArray("roots");
        Map<String, JsonObject> out = new HashMap<>();
        for (JsonElement e : arr) {
            JsonObject r = e.getAsJsonObject();
            String verbs = r.getAsJsonArray("methods").toString();
            out.put(verbs + " " + r.get("route").getAsString(), r);
        }
        return out;
    }

    private static String status(Map<String, JsonObject> roots, String key) {
        return roots.get(key).getAsJsonObject("auth").get("status").getAsString();
    }

    @Test
    void antPatternsMatchTheWaySpringDoes() {
        assertTrue(Security.matches("/api/**", "/api"));
        assertTrue(Security.matches("/api/**", "/api/users/{login}"));
        assertFalse(Security.matches("/api/**", "/apix"));
        assertTrue(Security.matches("/*.js", "/main.js"));
        assertFalse(Security.matches("/*.js", "/a/main.js"));
        assertTrue(Security.matches("/api/users/{id}", "/api/users/{login}"));
    }

    @Test
    void theFirstChainRuleInSourceOrderDecidesAndAnUnreadableRuleMakesTheRestUnknown() throws Exception {
        Map<String, JsonObject> r = roots("src/main/java/app/config/SecurityConfiguration.java", CHAIN,
            "src/main/java/app/web/Api.java", CONTROLLER);
        assertEquals(7, r.size(), r.keySet().toString());
        assertEquals("open", status(r, "[\"POST\"] /api/authenticate"));      // its verb's permitAll
        assertEquals("open", status(r, "[\"POST\"] /api/register"));
        // GET /api/authenticate passes the POST-only rule, then meets the unreadable matcher: unknown, never login
        assertEquals("unknown", status(r, "[\"GET\"] /api/authenticate"));
        assertEquals("unknown", status(r, "[\"GET\"] /api/users"));            // a constant path, resolved
    }

    @Test
    void everyLayerApplies_aLoginAnywhereIsALoginAndOpenNeedsEveryLayerOpen() throws Exception {
        String chain = CHAIN.replace(".requestMatchers(someMatcher()).permitAll()", "")
            .replace(".requestMatchers(\"/api/**\").authenticated()", ".requestMatchers(\"/api/**\").authenticated().anyRequest().permitAll()");
        Map<String, JsonObject> r = roots("src/main/java/app/config/SecurityConfiguration.java", chain,
            "src/main/java/app/web/Api.java", CONTROLLER);
        assertEquals("login", status(r, "[\"GET\"] /api/authenticate"));        // the chain's /api/** authenticated()
        assertEquals("login", status(r, "[\"GET\"] /api/open-by-annotation"));  // permitAll() annotation, chain still asks
        assertEquals("login", status(r, "[\"POST\"] /api/register-admin"));     // "/api/register" is exact: not this route
        assertEquals("login", status(r, "[] /api/any"));
    }

    @Test
    void aVerbRuleThatOpensSomeVerbsOfAnAnyVerbRouteMakesItOpen() throws Exception {
        String chain = CHAIN.replace("\"/api/authenticate\").permitAll()", "\"/api/any\").permitAll()")
            .replace(".requestMatchers(someMatcher()).permitAll()", "");
        Map<String, JsonObject> r = roots("src/main/java/app/config/SecurityConfiguration.java", chain,
            "src/main/java/app/web/Api.java", CONTROLLER);
        assertEquals("open", status(r, "[] /api/any"));                         // POST is open: never hidden
    }

    @Test
    void withNoChainAndNoSecurityOnTheClasspathTheRouteIsUnknown() throws Exception {
        Map<String, JsonObject> r = roots("src/main/java/app/web/Api.java", CONTROLLER);
        assertEquals("unknown", status(r, "[\"POST\"] /api/register"));
        assertEquals("open", status(r, "[\"GET\"] /api/open-by-annotation"));    // only the annotation said something
        assertEquals("login", status(r, "[\"POST\"] /api/register-admin"));
    }
}
