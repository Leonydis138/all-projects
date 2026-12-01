import OpenAI from "openai";

// Only initialize OpenAI if we have an API key
let openai: OpenAI | null = null;

// Check if API key exists
if (process.env.OPENAI_API_KEY) {
  // the newest OpenAI model is "gpt-4o" which was released May 13, 2024. do not change this unless explicitly requested by the user
  openai = new OpenAI({ apiKey: process.env.OPENAI_API_KEY });
}

/**
 * Analyze code using OpenAI
 */
export async function analyzeCodeWithAI(
  code: string,
  language: string,
  optimizationTypes: string[],
  applicableDomains?: string[]
): Promise<any> {
  // Check if OpenAI is available
  if (!openai) {
    throw new Error("AI_PROVIDER_UNAVAILABLE: CodeEvolve analysis requires an explicitly configured AI provider; mock analysis is disabled.");
  }
  
  try {
    const prompt = `
As an AI code optimizer specializing in ${optimizationTypes.join(", ")}, 
please analyze the following ${language} code:

\`\`\`${language}
${code}
\`\`\`

${
  applicableDomains && applicableDomains.length
    ? `Apply techniques from the ${applicableDomains.join(
        ", "
      )} domains where applicable.`
    : ""
}

Please provide a detailed analysis and optimization with:
1. An improved version of the code
2. A performance score (0-100)
3. A security score (0-100)
4. A readability score (0-100)
5. Lines that were optimized (line numbers)
6. Overall improvement percentage
7. Specific insights about each optimization
8. Domain knowledge applied (if any)

Format your response as a JSON object with the following structure:
{
  "optimizedCode": "string",
  "metrics": {
    "performanceScore": number,
    "securityScore": number,
    "readabilityScore": number,
    "improvementPercentage": number,
    "optimizedLines": [number, number, ...]
  },
  "insights": [
    {
      "type": "performance|security|readability",
      "description": "string",
      "appliedTechnique": "string",
      "impact": "string"
    }
  ],
  "domains": [
    {
      "name": "string",
      "algorithms": ["string", "string", ...]
    }
  ]
}`;

    const response = await openai.chat.completions.create({
      model: "gpt-4o",
      messages: [
        {
          role: "system",
          content:
            "You are an expert code analyzer and optimizer. You can improve code performance, security, and readability. You always respond with JSON in the required format.",
        },
        {
          role: "user",
          content: prompt,
        },
      ],
      response_format: { type: "json_object" },
    });

    // Parse the JSON response
    return JSON.parse(response.choices[0].message.content || "{}");
  } catch (error: any) {
    console.error("OpenAI API error:", error);
    throw new Error(`Failed to analyze code with AI: ${error.message}`);
  }
}

/**
 * Analyze a research paper using OpenAI
 */
export async function analyzeResearchPaper(
  paperContent: string,
  title: string,
  requestedAnalysis: {
    summarize?: boolean;
    extractConcepts?: boolean;
    evaluateRigor?: boolean;
    findConnections?: boolean;
  } = {}
): Promise<any> {
  // Check if OpenAI is available
  if (!openai) {
    throw new Error("AI_PROVIDER_UNAVAILABLE: research analysis requires an explicitly configured AI provider; mock analysis is disabled.");
  }
  
  try {
    const { summarize = true, extractConcepts = true, evaluateRigor = true, findConnections = true } = requestedAnalysis;

    let promptAnalysisRequests = "";
    let responseFormat = "{\n";
    
    if (summarize) {
      promptAnalysisRequests += "\n1. A concise summary of the paper's main contributions and findings";
      responseFormat += '  "summary": "string",\n';
    }
    
    if (extractConcepts) {
      const num = summarize ? 2 : 1;
      promptAnalysisRequests += `\n${num}. Key concepts, techniques, and mathematical frameworks used`;
      responseFormat += '  "key_concepts": ["string", "string", ...],\n';
    }
    
    if (evaluateRigor) {
      let num = 1;
      if (summarize) num++;
      if (extractConcepts) num++;
      promptAnalysisRequests += `\n${num}. An evaluation of the mathematical/logical rigor`;
      responseFormat += '  "rigor_evaluation": "string",\n';
    }
    
    if (findConnections) {
      let num = 1;
      if (summarize) num++;
      if (extractConcepts) num++;
      if (evaluateRigor) num++;
      promptAnalysisRequests += `\n${num}. Connections to existing knowledge in the field and potential applications`;
      responseFormat += '  "connections": ["string", "string", ...],\n';
    }
    
    responseFormat += '  "recommendation": "string"\n}';

    const prompt = `
Please analyze the following research paper "${title}":

${paperContent}

Provide the following analysis:${promptAnalysisRequests}

Format your response as a JSON object with the following structure:
${responseFormat}`;

    const response = await openai.chat.completions.create({
      model: "gpt-4o",
      messages: [
        {
          role: "system",
          content:
            "You are an expert research analyst with deep knowledge in computer science, mathematics, and theoretical physics. You can analyze complex research papers and provide insightful analysis. You always respond with JSON in the required format.",
        },
        {
          role: "user",
          content: prompt,
        },
      ],
      response_format: { type: "json_object" },
    });

    // Parse the JSON response
    return JSON.parse(response.choices[0].message.content || "{}");
  } catch (error: any) {
    console.error("OpenAI API error:", error);
    throw new Error(`Failed to analyze research paper: ${error.message}`);
  }
}
