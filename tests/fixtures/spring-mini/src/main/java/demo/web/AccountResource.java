package demo.web;

import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/api")
public class AccountResource {
    @PostMapping("/register")
    public void register() {}

    @GetMapping("/account")
    public String account() { return "me"; }

    @PreAuthorize("hasAuthority('ROLE_ADMIN')")
    @DeleteMapping("/admin/users/{login}")
    public void deleteUser(@PathVariable String login) {}
}
