// A single ordinary Axios request. No automatic retries, cookies, or browser emulation.
import axios from 'axios';

try {
  const input = JSON.parse(process.argv[2]);
  if (!Number.isInteger(input.page) || input.page < 1 || input.page > 100 || input.city !== 5000
      || !/^\d+(?:\.\d+)?-\d+(?:\.\d+)?$/.test(input.rooms)
      || !/^\d+-\d+$/.test(input.price)) throw Error('Invalid Yad2 request parameters');
  const params = {rooms: input.rooms, price: input.price, priceOnly: 1, forceLdLoad: true, city: input.city, page: input.page};
  const response = await axios.get('https://www.yad2.co.il/api/pre-load/getFeedIndex/realestate/rent', {
    params, timeout: 25000, maxContentLength: 8000000, maxBodyLength: 8000000,
    maxRedirects: 5, responseType: 'arraybuffer',
    beforeRedirect(options) {
      if (options.protocol !== 'https:' || options.hostname !== 'www.yad2.co.il') {
        throw Error('Yad2 redirected outside the configured HTTPS host; stopped');
      }
    },
  });
  if (!String(response.headers['content-type']).includes('application/json')) {
    throw Error('Yad2 Axios returned non-JSON, possibly a challenge page; stopped');
  }
  process.stdout.write(response.data);
} catch (error) {
  const detail = error.cause?.message?.startsWith('Yad2 ') ? error.cause.message : error.message;
  const message = error.response ? `Yad2 Axios HTTP ${error.response.status}; stopped`
    : detail?.startsWith('Yad2 ') || detail === 'Invalid Yad2 request parameters'
      ? detail : `Yad2 Axios request failed (${error.code || 'invalid request'}); stopped`;
  process.stderr.write(JSON.stringify({error: message}));
  process.exitCode = 1;
}
