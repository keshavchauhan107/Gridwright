import { Pipe, PipeTransform } from '@angular/core';
import { marked } from 'marked';

/** Markdown to HTML for assistant text. Bind with [innerHTML] so Angular sanitises the result. */
@Pipe({ name: 'markdown' })
export class MarkdownPipe implements PipeTransform {
  transform(text: string): string {
    return marked.parse(text, { async: false, gfm: true, breaks: true }) as string;
  }
}
