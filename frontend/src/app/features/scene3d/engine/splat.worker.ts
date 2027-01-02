/** The worker of the splats: what it can do is in splat-tiles.ts, what is asked of it comes from splats.ts. */
import { answer } from './splat-work';

addEventListener('message', ({ data }) => answer(data, (reply, moved) => postMessage(reply, { transfer: moved })));
