// render-prompt executes the paperless-gpt prompt template the way paperless-gpt does
// (Go text/template) for every combination of current correspondent and document type,
// and fails when the template does not execute or when the part in front of the
// document content differs between them: paperless-gpt sends that part as the cached
// prompt prefix, so it must be the same for every document.
//
// It uses only the standard library so that `go run` needs no module. Template
// functions from sprig that the prompt uses are stubbed below; a new one fails here
// with "function not defined" and needs a stub.
//
// The data keys are exactly those of jsonPromptData in paperless-gpt
// (internal/service/suggestion_service.go), and a key outside them fails the check:
// paperless-gpt would render it as "<no value>". A key added to or removed from
// jsonPromptData is not noticed here and has to be copied over by hand.
//
// Usage: go run render-prompt.go <prompt.tmpl>
package main

import (
	"bytes"
	"fmt"
	"os"
	"strings"
	"text/template"
)

const content = "@@CONTENT@@"

func main() {
	raw, err := os.ReadFile(os.Args[1])
	if err != nil {
		fail("%v", err)
	}
	funcs := template.FuncMap{"join": func(sep string, items []string) string { return strings.Join(items, sep) }}
	tmpl, err := template.New("prompt").Funcs(funcs).Option("missingkey=error").Parse(string(raw))
	if err != nil {
		fail("parse: %v", err)
	}

	var prefix string
	for i, current := range [][2]string{{"", ""}, {"@@CORRESPONDENT@@", ""}, {"", "@@TYPE@@"}, {"@@CORRESPONDENT@@", "@@TYPE@@"}} {
		var out bytes.Buffer
		err := tmpl.Execute(&out, map[string]any{
			"Language": "German", "Content": content,
			"PromptPreamble": "preamble", "PromptPostamble": "postamble",
			"AvailableTags": []string{"a"}, "AvailableCorrespondents": []string{"b"}, "AvailableDocumentTypes": []string{"c"},
			"BlackList": []string{"d"}, "BlackListTags": []string{"e"},
			"TitleExplanation": "", "TagsExplanation": "", "CorrespondentExplanation": "", "DocumentTypeExplanation": "",
			"CurrentCorrespondent": current[0], "CurrentDocumentType": current[1],
		})
		if err != nil {
			fail("execute with current values %q: %v", current, err)
		}
		text := out.String()
		at := strings.LastIndex(text, content)
		if at < 0 {
			fail("the rendered prompt does not contain the document content")
		}
		for _, value := range current {
			if value != "" && strings.Count(text[at:], value) != 1 {
				fail("current value %s does not appear exactly once after the content", value)
			}
		}
		if current == [2]string{} && strings.Contains(text[at:], "Bisherige Werte") {
			fail("the current-values section is rendered for a document without current values")
		}
		if i == 0 {
			prefix = text[:at]
		} else if text[:at] != prefix {
			fail("the part in front of the content changes with the current values %q", current)
		}
	}
}

func fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(1)
}
