# cit performance comparison

- old: baseline-quick (2026-12-15T16:00:04+00:00, cfdt 5ddbf8c1307b, src modified)
- new: plugins-quick (2026-12-15T21:41:49+00:00, cfdt 8f3d754e7939, src modified)

## Totals

| scenario | step | old s | new s | ratio | |
|---|---|---:|---:|---:|---|
| many-small | total | 7.771 | 7.081 | 0.91 |  |
| large-text | total | 6.688 | 7.503 | 1.12 | SLOWER |
| large-binary | total | 3.870 | 3.260 | 0.84 | faster |
| mixed | total | 3.088 | 2.685 | 0.87 | faster |
| wide | total | 3.582 | 3.016 | 0.84 | faster |
| deep | total | 2.276 | 2.116 | 0.93 |  |

## Steps

| scenario | step | old s | new s | ratio | |
|---|---|---:|---:|---:|---|
| many-small | init | 0.296 | 0.281 | 0.95 |  |
| many-small | add all | 0.269 | 0.273 | 1.01 |  |
| many-small | commit initial | 0.257 | 0.259 | 1.01 |  |
| many-small | tag | 0.183 | 0.188 | 1.03 |  |
| many-small | status clean | 0.265 | 0.292 | 1.10 | SLOWER |
| many-small | log | 0.181 | 0.180 | 0.99 |  |
| many-small | status dirty | 0.280 | 0.280 | 1.00 |  |
| many-small | diff | 0.264 | 0.266 | 1.01 |  |
| many-small | add changes | 0.265 | 0.270 | 1.02 |  |
| many-small | commit changes | 0.272 | 0.278 | 1.02 |  |
| many-small | checkout -b side | 0.339 | 0.341 | 1.01 |  |
| many-small | commit side | 0.452 | 0.382 | 0.84 | faster |
| many-small | checkout main | 0.465 | 0.349 | 0.75 | faster |
| many-small | add main | 0.334 | 0.292 | 0.87 | faster |
| many-small | commit main | 0.399 | 0.303 | 0.76 | faster |
| many-small | merge side | 0.510 | 0.429 | 0.84 | faster |
| many-small | verify | 0.300 | 0.237 | 0.79 | faster |
| many-small | blame largest | 0.375 | 0.290 | 0.77 | faster |
| many-small | squash | 1.020 | 0.917 | 0.90 | faster |
| many-small | undo squash | 0.176 | 0.179 | 1.02 |  |
| many-small | clone | 0.678 | 0.597 | 0.88 | faster |
| many-small | journal | 0.191 | 0.197 | 1.03 |  |
| large-text | init | 0.027 | 0.019 | 0.69 | faster |
| large-text | add all | 0.027 | 0.026 | 0.99 |  |
| large-text | commit initial | 0.458 | 0.443 | 0.97 |  |
| large-text | tag | 0.021 | 0.019 | 0.93 |  |
| large-text | status clean | 0.028 | 0.025 | 0.90 |  |
| large-text | log | 0.021 | 0.019 | 0.90 |  |
| large-text | status dirty | 0.044 | 0.032 | 0.71 | faster |
| large-text | diff | 0.391 | 0.320 | 0.82 | faster |
| large-text | add changes | 0.029 | 0.026 | 0.91 |  |
| large-text | commit changes | 0.968 | 0.859 | 0.89 | faster |
| large-text | checkout -b side | 0.038 | 0.035 | 0.93 |  |
| large-text | commit side | 0.347 | 0.434 | 1.25 | SLOWER |
| large-text | checkout main | 0.030 | 0.021 | 0.69 | faster |
| large-text | add main | 0.044 | 0.032 | 0.74 | faster |
| large-text | commit main | 1.002 | 0.885 | 0.88 | faster |
| large-text | merge side | 0.499 | 0.465 | 0.93 |  |
| large-text | verify | 0.391 | 0.411 | 1.05 |  |
| large-text | blame largest | 0.453 | 1.527 | 3.37 | SLOWER |
| large-text | squash | 1.750 | 1.813 | 1.04 |  |
| large-text | undo squash | 0.009 | 0.023 | 2.55 | SLOWER |
| large-text | clone | 0.102 | 0.047 | 0.46 | faster |
| large-text | journal | 0.008 | 0.021 | 2.60 | SLOWER |
| large-binary | init | 0.028 | 0.023 | 0.83 | faster |
| large-binary | add all | 0.027 | 0.026 | 0.98 |  |
| large-binary | commit initial | 0.178 | 0.159 | 0.89 | faster |
| large-binary | tag | 0.020 | 0.020 | 1.04 |  |
| large-binary | status clean | 0.025 | 0.026 | 1.04 |  |
| large-binary | log | 0.019 | 0.020 | 1.03 |  |
| large-binary | status dirty | 0.041 | 0.031 | 0.76 | faster |
| large-binary | diff | 0.032 | 0.032 | 0.99 |  |
| large-binary | add changes | 0.028 | 0.028 | 1.00 |  |
| large-binary | commit changes | 0.254 | 0.230 | 0.91 |  |
| large-binary | checkout -b side | 0.035 | 0.034 | 1.00 |  |
| large-binary | commit side | 0.441 | 0.307 | 0.70 | faster |
| large-binary | checkout main | 0.097 | 0.040 | 0.41 | faster |
| large-binary | add main | 0.106 | 0.033 | 0.31 | faster |
| large-binary | commit main | 0.377 | 0.311 | 0.82 | faster |
| large-binary | merge side | 0.432 | 0.409 | 0.95 |  |
| large-binary | verify | 0.312 | 0.311 | 1.00 |  |
| large-binary | blame largest | 0.432 | 0.371 | 0.86 | faster |
| large-binary | squash | 0.741 | 0.709 | 0.96 |  |
| large-binary | undo squash | 0.023 | 0.023 | 1.01 |  |
| large-binary | clone | 0.203 | 0.095 | 0.47 | faster |
| large-binary | journal | 0.021 | 0.021 | 1.00 |  |
| mixed | init | 0.145 | 0.073 | 0.50 | faster |
| mixed | add all | 0.088 | 0.076 | 0.86 | faster |
| mixed | commit initial | 0.188 | 0.164 | 0.87 | faster |
| mixed | tag | 0.075 | 0.052 | 0.69 | faster |
| mixed | status clean | 0.092 | 0.073 | 0.79 | faster |
| mixed | log | 0.064 | 0.052 | 0.81 | faster |
| mixed | status dirty | 0.092 | 0.080 | 0.86 | faster |
| mixed | diff | 0.102 | 0.080 | 0.78 | faster |
| mixed | add changes | 0.082 | 0.076 | 0.93 |  |
| mixed | commit changes | 0.188 | 0.165 | 0.88 | faster |
| mixed | checkout -b side | 0.117 | 0.096 | 0.83 | faster |
| mixed | commit side | 0.213 | 0.196 | 0.92 |  |
| mixed | checkout main | 0.115 | 0.096 | 0.84 | faster |
| mixed | add main | 0.096 | 0.081 | 0.84 | faster |
| mixed | commit main | 0.189 | 0.170 | 0.90 |  |
| mixed | merge side | 0.184 | 0.196 | 1.07 |  |
| mixed | verify | 0.134 | 0.124 | 0.93 |  |
| mixed | blame largest | 0.172 | 0.155 | 0.90 |  |
| mixed | squash | 0.455 | 0.424 | 0.93 |  |
| mixed | undo squash | 0.062 | 0.059 | 0.95 |  |
| mixed | clone | 0.174 | 0.142 | 0.82 | faster |
| mixed | journal | 0.061 | 0.055 | 0.90 | faster |
| wide | init | 0.166 | 0.138 | 0.83 | faster |
| wide | add all | 0.125 | 0.110 | 0.88 | faster |
| wide | commit initial | 0.112 | 0.107 | 0.96 |  |
| wide | tag | 0.094 | 0.077 | 0.82 | faster |
| wide | status clean | 0.133 | 0.106 | 0.80 | faster |
| wide | log | 0.091 | 0.076 | 0.83 | faster |
| wide | status dirty | 0.140 | 0.111 | 0.79 | faster |
| wide | diff | 0.154 | 0.109 | 0.71 | faster |
| wide | add changes | 0.129 | 0.112 | 0.87 | faster |
| wide | commit changes | 0.136 | 0.114 | 0.84 | faster |
| wide | checkout -b side | 0.163 | 0.138 | 0.85 | faster |
| wide | commit side | 0.193 | 0.159 | 0.83 | faster |
| wide | checkout main | 0.163 | 0.141 | 0.86 | faster |
| wide | add main | 0.139 | 0.122 | 0.88 | faster |
| wide | commit main | 0.155 | 0.135 | 0.87 | faster |
| wide | merge side | 0.276 | 0.176 | 0.64 | faster |
| wide | verify | 0.110 | 0.102 | 0.92 |  |
| wide | blame largest | 0.148 | 0.131 | 0.88 | faster |
| wide | squash | 0.510 | 0.430 | 0.84 | faster |
| wide | undo squash | 0.076 | 0.076 | 1.00 |  |
| wide | clone | 0.288 | 0.268 | 0.93 |  |
| wide | journal | 0.079 | 0.078 | 0.99 |  |
| deep | init | 0.079 | 0.073 | 0.93 |  |
| deep | add all | 0.227 | 0.090 | 0.40 | faster |
| deep | commit initial | 0.075 | 0.076 | 1.01 |  |
| deep | tag | 0.062 | 0.063 | 1.01 |  |
| deep | status clean | 0.089 | 0.087 | 0.99 |  |
| deep | log | 0.063 | 0.063 | 1.00 |  |
| deep | status dirty | 0.091 | 0.093 | 1.01 |  |
| deep | diff | 0.089 | 0.088 | 0.99 |  |
| deep | add changes | 0.091 | 0.093 | 1.02 |  |
| deep | commit changes | 0.079 | 0.078 | 0.99 |  |
| deep | checkout -b side | 0.126 | 0.115 | 0.91 |  |
| deep | commit side | 0.113 | 0.112 | 0.99 |  |
| deep | checkout main | 0.121 | 0.118 | 0.97 |  |
| deep | add main | 0.096 | 0.095 | 0.99 |  |
| deep | commit main | 0.085 | 0.087 | 1.02 |  |
| deep | merge side | 0.130 | 0.135 | 1.04 |  |
| deep | verify | 0.074 | 0.076 | 1.02 |  |
| deep | blame largest | 0.103 | 0.104 | 1.01 |  |
| deep | squash | 0.198 | 0.198 | 1.00 |  |
| deep | undo squash | 0.066 | 0.063 | 0.95 |  |
| deep | clone | 0.155 | 0.145 | 0.93 |  |
| deep | journal | 0.064 | 0.065 | 1.01 |  |
