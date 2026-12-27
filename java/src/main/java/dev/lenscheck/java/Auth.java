package dev.lenscheck.java;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import java.util.ArrayList;
import java.util.List;

/**
 * Who may call an endpoint, from one layer (an annotation or the security filter chain) or several combined.
 * Spring applies every layer (the filter chain, then method security), so a login at any layer is a login; open
 * means no layer asks for one. Anything unread is unknown, never login: an open endpoint shown as protected is the
 * error that hides exposure.
 */
record Auth(String status, List<String> items, String note) {
    static final String LOGIN = "login", OPEN = "open", UNKNOWN = "unknown", APP_KEY = "app-key";

    static Auth login(String item, String note) {
        return new Auth(LOGIN, List.of(item), note);
    }

    static Auth open(String item, String note) {
        return new Auth(OPEN, List.of(item), note);
    }

    static Auth unknown(String item, String note) {
        return new Auth(UNKNOWN, item == null ? List.of() : List.of(item), note);
    }

    static Auth appKey(String item, String note) {
        return new Auth(APP_KEY, List.of(item), note);
    }

    /** All layers that said something (nulls are layers with nothing to say). */
    static Auth combine(Auth... layers) {
        List<Auth> said = new ArrayList<>();
        for (Auth a : layers) if (a != null) said.add(a);
        if (said.isEmpty()) return null;
        for (String s : new String[] {LOGIN, UNKNOWN, APP_KEY, OPEN}) {
            List<Auth> hits = said.stream().filter(a -> a.status.equals(s)).toList();
            if (!hits.isEmpty()) {
                List<String> items = new ArrayList<>();
                for (Auth a : said) items.addAll(a.items);
                return new Auth(s, items, hits.get(0).note);
            }
        }
        return said.get(0);
    }

    JsonObject json() {
        JsonObject o = new JsonObject();
        o.addProperty("status", status);
        JsonArray arr = new JsonArray();
        items.forEach(arr::add);
        o.add("items", arr);
        o.addProperty("note", note == null ? "" : note);
        return o;
    }
}
