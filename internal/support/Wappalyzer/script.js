(async function() {
  %WAPPALYZER%;
  const wappalyzer_technologies = %TECHNOLOGIES%;
  const wappalyzer_categories = %CATEGORIES%;
  const cookies = %COOKIES%;
  const responseHeaders = %RESPONSE_HEADERS%;
  const dns = %DNS%;
  const extraCss = %EXTRA_CSS%;
  const xhr = %XHR%;
  Wappalyzer.setTechnologies(wappalyzer_technologies);
  Wappalyzer.setCategories(wappalyzer_categories);

  async function runWappalyzer() {
    // CSS rules (cap each stylesheet to 1,000,000 chars, matching upstream driver.js)
    const maxCssLength = 1000000
    let css = []
    try {
      for (const sheet of Array.from(document.styleSheets)) {
        try {
          let sheetLength = 0
          for (const rule of Array.from(sheet.cssRules)) {
            const sep = sheetLength > 0 ? 1 : 0
            if (sheetLength + sep >= maxCssLength) {
              break
            }
            const text = rule.cssText
            if (!text) {
              continue
            }
            const remaining = maxCssLength - sheetLength - sep
            if (text.length >= remaining) {
              css.push(text.slice(0, remaining))
              break
            }
            css.push(text)
            sheetLength += sep + text.length
          }
        } catch (error) {
          // Cross-origin stylesheet; skip and continue
        }
      }
    } catch (error) {
      // Continue
    }
    if (Array.isArray(extraCss)) {
      for (const sheet of extraCss) {
        if (typeof sheet === 'string' && sheet.length) {
          css.push(sheet.length > maxCssLength ? sheet.slice(0, maxCssLength) : sheet)
        }
      }
    }
    css = css.join('\n')
      
    // Script tags
    const scripts = Array.from(document.scripts)
      .filter(({ src }) => src)
      .map(({ src }) => src)
      .filter((script) => script.indexOf('data:text/javascript;') !== 0)    

    // Meta tags
    const meta = Array.from(document.querySelectorAll('meta')).reduce(
      (metas, meta) => {
        const key = meta.getAttribute('name') || meta.getAttribute('property')
        if (key) {
          metas[key.toLowerCase()] = metas[key.toLowerCase()] || [];
          metas[key.toLowerCase()].push(meta.getAttribute('content'));
        }
        return metas
      },
      {}
    )

    // Run the analysis 
    const html = new window.XMLSerializer().serializeToString(document);
    const text = document.body && document.body.innerText;
    const items = {
      url: window.top.location.href,
      html: html,
      text: text,
      css: css,
      headers: responseHeaders,
      meta: meta,
      cookies: cookies,
      scriptSrc: scripts,
      dns: dns
    };
    let detections = await Wappalyzer.analyze(items);
    const xhrTargets = normalizeXhr(xhr);
    let dom = getDom(Wappalyzer.technologies);
    detections = detections.concat(analyzeDom(dom, Wappalyzer.technologies));
    let js = getJs(Wappalyzer.technologies);
    detections = detections.concat(analyzeJS(js, Wappalyzer.technologies));
    detections = detections.concat(analyzeXhr(xhrTargets, Wappalyzer.technologies));
    let resolved = Wappalyzer.resolve(detections);

    // Re-run analysis for technologies that depend on detected technologies or categories
    // until no new dependent technologies match (evaluating each at most once).
    const evaluated = new Set();
    while (true) {
      const resolvedNames = new Set(resolved.map(({ name }) => name));
      const resolvedCategories = new Set(
        resolved.flatMap(({ categories }) => categories.map(({ id }) => id))
      );
      const nextTech = [];
      const queue = (technologies) => {
        for (const tech of technologies) {
          if (!evaluated.has(tech.name)) {
            evaluated.add(tech.name);
            nextTech.push(tech);
          }
        }
      };
      for (const { name, technologies } of Wappalyzer.requires) {
        if (resolvedNames.has(name)) {
          queue(technologies);
        }
      }
      for (const { categoryId, technologies } of Wappalyzer.categoryRequires) {
        if (resolvedCategories.has(categoryId)) {
          queue(technologies);
        }
      }
      if (!nextTech.length) {
        break;
      }
      detections = detections.concat(await Wappalyzer.analyze(items, nextTech));
      dom = getDom(nextTech);
      detections = detections.concat(analyzeDom(dom, nextTech));
      js = getJs(nextTech);
      detections = detections.concat(analyzeJS(js, nextTech));
      detections = detections.concat(analyzeXhr(xhrTargets, nextTech));
      resolved = Wappalyzer.resolve(detections);
    }

    // Parse the results into something useful
    let categories = {};
    let apps = {};
    let dedupe = {};
    let detected = {};

    for (let entry of resolved) {
      try {
        if (entry) {
          const app = entry.name.replaceAll(",", "");
          const version = entry.version.replaceAll(",", "");;
          detected[app] = entry;
          for (let catEntry of entry.categories) {
            let category = catEntry.name.replaceAll(",", "");;
            if (!category.length) {
              category = catEntry.slug;
            }
            if (category.length) {
              const key = category + ';' + app + ';' + version;
              if (dedupe[key] === undefined) {
                dedupe[key] = true;
                if (categories[category] === undefined) {
                  categories[category] = '';
                }
                if (apps[app] === undefined) {
                  apps[app] = '';
                }
                let app_name = app;
                if (version && version.length) {
                  app_name += ' ' + version;
                  if (!apps[app].length || apps[app].indexOf(version) === -1) {
                    if (apps[app].length) {
                      apps[app] += ',';
                    }
                    apps[app] += version;
                  }
                }
                if (categories[category].length) {
                  categories[category] += ',';
                }
                categories[category] += app_name;
              }
            }
          }
        }
      } catch(e) {
      }
    }

    let wptResult = JSON.stringify({
      categories: categories,
      apps: apps,
      technologies: detected,
      resolved: resolved
    });
    return wptResult;
  }

  function toScalar(value) {
    return typeof value === 'string' || typeof value === 'number'
      ? value
      : !!value
  }

  // Returns null (no '*'), false (invalid '*'), or the non-empty trailing prefix.
  // Prefix matching inspects enumerable own properties only.
  function getPropertyWildcard(property) {
    const idx = property.indexOf('*')
    if (idx === -1) {
      return null
    }
    if (idx !== property.length - 1) {
      return false
    }
    const prefix = property.slice(0, -1)
    return prefix.length ? prefix : false
  }

  function getChainWildcard(chain) {
    const idx = chain.indexOf('*')
    if (idx === -1) {
      return null
    }
    if (idx !== chain.length - 1) {
      return false
    }
    const parts = chain.split('.')
    const prefix = parts.pop().slice(0, -1)
    return prefix.length ? { parentParts: parts, prefix } : false
  }

  function getOwnKeys(obj, cache) {
    let keys = cache.get(obj)
    if (!keys) {
      try {
        keys = Object.keys(obj)
      } catch (error) {
        keys = []
      }
      cache.set(obj, keys)
    }
    return keys
  }

  function recordBestWildcard(wildcardBest, key, detections) {
    for (const detection of detections) {
      const prev = wildcardBest.get(key)
      if (
        !prev ||
        detection.pattern.confidence > prev.pattern.confidence ||
        (detection.pattern.confidence === prev.pattern.confidence &&
          (detection.version || '').length > (prev.version || '').length)
      ) {
        wildcardBest.set(key, detection)
      }
    }
  }

  function getJs(technologies) {
    let keysCache = null

    return technologies
      .filter(({ js }) => Object.keys(js).length)
      .map(({ name, js }) => ({ name, js, chains: Object.keys(js) }))
      .reduce((technologies, { name, js, chains }) => {
        chains.forEach((rawChain) => {
          const rawWildcard = getChainWildcard(rawChain)
          if (rawWildcard === false) {
            return
          }

          const chain = rawChain.replace(/\[([^\]]+)\]/g, '.$1')
          const wildcard = rawWildcard ? getChainWildcard(chain) : null

          if (wildcard === false) {
            return
          }

          if (wildcard) {
            let target = window
            try {
              for (const method of wildcard.parentParts) {
                if (
                  target &&
                  (typeof target === 'object' ||
                    typeof target === 'function') &&
                  Object.prototype.hasOwnProperty.call(target, method)
                ) {
                  target = target[method]
                } else {
                  target = '__UNDEFINED__'
                  break
                }
              }
            } catch (error) {
              target = '__UNDEFINED__'
            }

            if (
              target === '__UNDEFINED__' ||
              !target ||
              (typeof target !== 'object' && typeof target !== 'function')
            ) {
              return
            }

            if (!keysCache) {
              keysCache = new WeakMap()
            }

            const patterns = js[rawChain]
            const existenceOnly =
              Array.isArray(patterns) &&
              patterns.length > 0 &&
              patterns.every((pattern) => pattern && pattern.value === '')
            const seen = existenceOnly ? null : new Set()

            for (const key of getOwnKeys(target, keysCache)) {
              if (!key.startsWith(wildcard.prefix)) {
                continue
              }

              let value
              try {
                value = target[key]
              } catch (error) {
                continue
              }

              const scalar = toScalar(value)
              if (existenceOnly) {
                technologies.push({ name, chain: rawChain, value: scalar })
                break
              }

              if (!seen.has(scalar)) {
                seen.add(scalar)
                technologies.push({ name, chain: rawChain, value: scalar })
              }
            }

            return
          }

          const value = chain
            .split('.')
            .reduce(
              (value, method) =>
                value &&
                value instanceof Object &&
                Object.prototype.hasOwnProperty.call(value, method)
                  ? value[method]
                  : '__UNDEFINED__',
              window
            )

          if (value !== '__UNDEFINED__') {
            technologies.push({
              name,
              chain: rawChain,
              value: toScalar(value),
            })
          }
        })

        return technologies
      }, []);
  }
  
  function analyzeJS(js, technologies) {
    const results = []
    const wildcardBest = new Map()

    js.forEach(({ name, chain, value }) => {
      const detections = Wappalyzer.analyzeManyToMany(
        technologies.find(({ name: _name }) => name === _name),
        'js',
        { [chain]: [value] }
      )

      if (getChainWildcard(chain)) {
        recordBestWildcard(wildcardBest, `${name}\0${chain}`, detections)
      } else {
        for (const detection of detections) {
          results.push(detection)
        }
      }
    })

    wildcardBest.forEach((detection) => results.push(detection))
    return results
  }

  function getDom(technologies) {
    let keysCache = null

    return technologies
      .filter(({ dom }) => dom && dom.constructor === Object)
      .reduce((technologies, { name, dom }) => {
        Object.keys(dom).forEach((selector) => {
          let nodes = []

          try {
            nodes = document.querySelectorAll(selector)
          } catch (error) {
            // Continue
          }

          if (!nodes.length) {
            return
          }

          dom[selector].forEach(({ exists, text, properties, attributes }) => {
            const propKeys = properties ? Object.keys(properties) : null
            const matchedWildcardProps = new Set()
            const seenWildcardValues = new Map()
            const wildcardOnly =
              !exists &&
              !text &&
              !attributes &&
              propKeys &&
              propKeys.length > 0 &&
              propKeys.every(
                (property) =>
                  Boolean(getPropertyWildcard(property)) &&
                  Boolean(
                    properties[property] && properties[property].value === ''
                  )
              )

            for (const node of nodes) {
              if (
                wildcardOnly &&
                matchedWildcardProps.size === propKeys.length
              ) {
                break
              }

              if (exists) {
                technologies.push({
                  name,
                  selector,
                  exists: '',
                })
              }

              if (text) {
                const value = node.textContent.trim()

                if (value) {
                  technologies.push({
                    name,
                    selector,
                    text: value,
                  })
                }
              }

              if (properties) {
                propKeys.forEach((property) => {
                  const wildcard = getPropertyWildcard(property)
                  if (wildcard === false) {
                    return
                  }

                  if (wildcard) {
                    if (matchedWildcardProps.has(property)) {
                      return
                    }

                    if (!keysCache) {
                      keysCache = new WeakMap()
                    }

                    const existenceOnly = Boolean(
                      properties[property] && properties[property].value === ''
                    )

                    for (const key of getOwnKeys(node, keysCache)) {
                      if (!key.startsWith(wildcard)) {
                        continue
                      }

                      let value
                      try {
                        value = node[key]
                      } catch (error) {
                        continue
                      }

                      if (typeof value === 'undefined') {
                        continue
                      }

                      const scalar = toScalar(value)
                      if (existenceOnly) {
                        matchedWildcardProps.add(property)
                        technologies.push({
                          name,
                          selector,
                          property,
                          value: scalar,
                        })
                        break
                      }

                      let seen = seenWildcardValues.get(property)
                      if (!seen) {
                        seen = new Set()
                        seenWildcardValues.set(property, seen)
                      }

                      if (!seen.has(scalar)) {
                        seen.add(scalar)
                        technologies.push({
                          name,
                          selector,
                          property,
                          value: scalar,
                        })
                      }
                    }

                    return
                  }

                  if (Object.prototype.hasOwnProperty.call(node, property)) {
                    const value = node[property]

                    if (typeof value !== 'undefined') {
                      technologies.push({
                        name,
                        selector,
                        property,
                        value: toScalar(value),
                      })
                    }
                  }
                })
              }

              if (attributes) {
                Object.keys(attributes).forEach((attribute) => {
                  if (node.hasAttribute(attribute)) {
                    const value = node.getAttribute(attribute)

                    technologies.push({
                      name,
                      selector,
                      attribute,
                      value: toScalar(value),
                    })
                  }
                })
              }
            }
          })
        })

        return technologies
      }, []);
  }

  function analyzeDom(dom, technologies) {
    const results = []
    const wildcardBest = new Map()

    dom.forEach(({ name, selector, exists, text, property, attribute, value }) => {
      const technology = technologies.find(({ name: _name }) => name === _name)
      let detections = []

      if (typeof exists !== 'undefined') {
        detections = Wappalyzer.analyzeManyToMany(technology, 'dom.exists', {
          [selector]: [''],
        })
      } else if (typeof text !== 'undefined') {
        detections = Wappalyzer.analyzeManyToMany(technology, 'dom.text', {
          [selector]: [text],
        })
      } else if (typeof property !== 'undefined') {
        detections = Wappalyzer.analyzeManyToMany(
          technology,
          `dom.properties.${property}`,
          {
            [selector]: [value],
          }
        )
        if (getPropertyWildcard(property)) {
          recordBestWildcard(
            wildcardBest,
            `${name}\0${selector}\0${property}`,
            detections
          )
          return
        }
      } else if (typeof attribute !== 'undefined') {
        detections = Wappalyzer.analyzeManyToMany(
          technology,
          `dom.attributes.${attribute}`,
          {
            [selector]: [value],
          }
        )
      }

      for (const detection of detections) {
        results.push(detection)
      }
    })

    wildcardBest.forEach((detection) => results.push(detection))
    return results
  }

  function normalizeXhr(items) {
    const hostnames = []
    const pathnames = []
    const hostPaths = []
    const seenHostnames = new Set()
    const seenPathnames = new Set()
    const seenHostPaths = new Set()
    const list = Array.isArray(items) ? items : items ? [items] : []

    for (const item of list) {
      if (typeof item !== 'string' || !item) {
        continue
      }

      const clean = item.split(/[?#]/, 1)[0]
      if (!clean) {
        continue
      }

      let hostname = ''
      let pathname = ''

      if (/^[a-z][a-z0-9+.-]*:\/\//i.test(clean)) {
        let parsed
        try {
          parsed = new URL(clean)
        } catch (error) {
          continue
        }
        if (
          (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') ||
          !parsed.hostname
        ) {
          continue
        }
        hostname = parsed.hostname.toLowerCase()
        pathname = parsed.pathname || '/'
      } else {
        const slashIndex = clean.indexOf('/')
        const rawHost = slashIndex === -1 ? clean : clean.slice(0, slashIndex)
        if (/^[a-z][a-z0-9+.-]*:(?!\d+$)/i.test(rawHost)) {
          continue
        }
        hostname = rawHost.replace(/:\d+$/, '').toLowerCase()
        pathname = slashIndex === -1 ? '' : clean.slice(slashIndex)
      }

      if (hostname && !seenHostnames.has(hostname)) {
        seenHostnames.add(hostname)
        hostnames.push(hostname)
      }
      if (pathname && !seenPathnames.has(pathname)) {
        seenPathnames.add(pathname)
        pathnames.push(pathname)
      }
      const hostPath = `${hostname}${pathname}`
      if (hostPath && !seenHostPaths.has(hostPath)) {
        seenHostPaths.add(hostPath)
        hostPaths.push(hostPath)
      }
    }

    return { hostnames, pathnames, hostPaths }
  }

  function analyzeXhr(targets, technologies) {
    const results = []
    if (!targets || !targets.hostPaths.length) {
      return results
    }

    const { hostnames, pathnames, hostPaths } = targets

    for (const technology of technologies) {
      const patterns = technology.xhr || []
      if (!patterns.length) {
        continue
      }

      for (const pattern of patterns) {
        const raw = typeof pattern.value === 'string' ? pattern.value : ''
        let candidates
        if (!raw.includes('/')) {
          candidates = hostnames
        } else if (raw.startsWith('/') || raw.startsWith('^/')) {
          candidates = pathnames
        } else {
          candidates = hostPaths
        }

        let best = null
        for (const value of candidates) {
          const matches = pattern.regex.exec(value)
          if (matches) {
            const version = Wappalyzer.resolveVersion(pattern, value)
            if (!best || (version || '').length > (best.version || '').length) {
              best = {
                technology,
                pattern: {
                  ...pattern,
                  type: 'xhr',
                  value,
                  match: matches[0],
                },
                version,
              }
            }
            if (!pattern.version) {
              break
            }
          }
        }

        if (best) {
          results.push(best)
        }
      }
    }

    return results
  }

  return runWappalyzer();
})();
