"use strict";

const DeskpalRichText = (() => {
    const escape = value => String(value ?? "").replace(/[&<>"']/g, char =>
        ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[char]);

    function webUrl(value) {
        if (!/^https?:\/\//i.test(value) || value.length > 8192 || /[\u0000-\u0020\u007f]/.test(value)) return null;
        try {
            const url = new URL(value);
            return url.hostname && !url.username && !url.password ? url.href : null;
        } catch {
            return null;
        }
    }

    const math = {
        name: "chatMath", level: "inline",
        start(source) { return source.search(/\$|\\[(\[]/); },
        tokenizer(source) {
            const block = /^(?:\$\$([\s\S]{1,4096}?)\$\$|\\\[([\s\S]{1,4096}?)\\\])/.exec(source);
            if (block) return {type: "chatMath", raw: block[0], text: block[1] ?? block[2], display: true};
            const inline = /^(?:\\\(([^\n]{1,4096}?)\\\)|\$(?![\s$])((?:\\.|[^\\\n$]){1,4096}?)\$(?![\d$]))/.exec(source);
            if (inline && !/\s$/.test(inline[1] ?? inline[2])) {
                return {type: "chatMath", raw: inline[0], text: inline[1] ?? inline[2], display: false};
            }
        },
        renderer(token) {
            try {
                const html = katex.renderToString(token.text, {output: "mathml", displayMode: token.display,
                    trust: false, strict: "error", maxExpand: 300, maxSize: 8});
                return '<span class="chat-math'+(token.display?' chat-math-display':'')+'">'+html+'</span>';
            } catch {
                return escape(token.raw);
            }
        }
    };

    const parser = new marked.Marked({gfm: true, breaks: true});
    parser.use({extensions: [math], renderer: {
        html({text}) { return escape(text); },
        link({href, tokens}) {
            const title = this.parser.parseInline(tokens);
            const url = webUrl(href);
            return url ? '<a href="'+escape(url)+'" target="_blank" rel="noopener noreferrer">'+title+'</a>' : title;
        },
        image({text}) { return escape(text); },
        code({text, lang}) {
            const label = String(lang || "").trim().split(/\s+/)[0];
            return '<div class="chat-code"><div class="chat-code-bar"><span>'+escape(label)+
                '</span><button type="button" data-chat-copy-code aria-label="复制代码">复制</button></div>'+
                '<pre><code>'+escape(text)+'</code></pre></div>';
        },
        table(token) {
            return '<div class="chat-table">'+marked.Renderer.prototype.table.call(this, token)+'</div>';
        }
    }});

    function render(text) {
        const source = String(text ?? "");
        try {
            if (source.length <= 131072) return '<div class="chat-rich">'+parser.parse(source)+'</div>';
        } catch {
            // An unusual or incomplete reply can always be read as plain text.
        }
        return '<div class="chat-rich chat-rich-plain">'+escape(source)+'</div>';
    }

    async function copy(text) {
        try {
            if (navigator.clipboard) {
                await navigator.clipboard.writeText(text);
                return true;
            }
        } catch {
            // Keep copy available on phone pages served over a private HTTP connection.
        }
        const focused = document.activeElement;
        const input = document.createElement("textarea");
        input.className = "chat-copy-field";
        input.value = text;
        input.readOnly = true;
        document.body.append(input);
        try {
            input.select();
            return document.execCommand("copy");
        } catch {
            return false;
        } finally {
            input.remove();
            focused?.focus({preventScroll: true});
        }
    }

    return {render, copy};
})();
